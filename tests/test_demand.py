"""Demand controller (firmware command 35): protocol decoding and the entities built from it."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.smartcloudage import demand_protocol as dp


@pytest.fixture(autouse=True)
def fast_requests():
    """Nobody answers most requests here: do not wait the real 6 s for each one."""
    with patch("custom_components.smartcloudage.demand.REQUEST_TIMEOUT_S", 0.3):
        yield

DEVICE = "controller-01"
TOPIC = f"CloudAge/{DEVICE}/OutTopic/"

STATE = {
    "enabled": 1, "power_w": 37140, "energy_wh": 12.5, "proj_w": 37600, "limit_w": 38000, "contract_w": 40000,
    "period": "peak", "time_valid": 1, "holiday": 0, "window_s": 900, "elapsed_s": 412, "shed": 8, "override": 0,
    "fault": 0, "sim_w": 0, "start": 0, "events": 5, "mode": "loop", "loads_w": [7380, 7410, -1, 0],
    "config": {
        "enabled": 1, "meters": [], "limit_w": 0, "base_w": 15000, "start_on": 1, "start_step_s": 7,
        "tariff": {"mode": "green"}, "limits": {"peak_contract_w": 40000},
        "loads": [
            {"out": 1, "power_w": 7400, "priority": 1, "in": 1, "name": "Carregador 1"},
            {"out": 2, "power_w": 7400, "priority": 1, "in": 2, "name": "Carregador 2"},
            {"out": 3, "power_w": 3000, "priority": 0},
            {"out": 4, "power_w": 7400, "priority": 1, "in": 4, "name": "Carregador 4"},
        ],
    },
}


def read_answer(state: dict) -> str:
    """Command-35 READ answer exactly as the firmware builds it: the state goes unescaped in a string."""
    return ('{"product":1,"protocol":"0.4.3","serial":"8C4B14B274FC","device":"' + DEVICE + '","response":{"type":3,'
            '"command":35,"status":"{' + json.dumps(state, ensure_ascii=False) + '}"},"signature":"' + DEVICE + '"}')


WRITE_OK = '{"product":1,"response":{"type":3,"command":35,"status":1},"signature":"' + DEVICE + '"}'


# ------------------------------------------------------------------------------------------------ protocol

def test_read_answer_is_decoded_although_it_is_not_json():
    raw = read_answer(STATE)
    with pytest.raises(ValueError):
        json.loads(raw)
    assert dp.is_demand_response(raw)
    assert dp.parse_demand_response(raw)["proj_w"] == 37600
    assert dp.parse_write_response(raw) is None


def test_write_answer_and_other_commands():
    assert dp.parse_write_response(WRITE_OK) is True
    assert dp.parse_demand_response(WRITE_OK) is None
    ir = '{"response":{"type":3,"command":32,"status":"{"initialized":1}"}}'
    assert not dp.is_demand_response(ir)


def test_spontaneous_event():
    raw = json.dumps({"message": "DEMAND_STATUS", "event": "shed", "out": 4, "status": STATE, "ms": 9})
    state, event, out = dp.parse_demand_event(raw)
    assert (state["shed"], event, out) == (8, "shed", 4)
    assert dp.parse_demand_event('{"message":"KeepAlive"}') == (None, None, None)


def test_spontaneous_event_in_envelope():
    """2.0.15k+: the event comes inside the spontaneous envelope."""
    raw = json.dumps({"product": 1, "firmware": "2.0.15k", "device": "X",
                      "message": {"message": "DEMAND_STATUS", "event": "shed", "out": 4, "status": STATE, "ms": 9},
                      "uptime": 10, "Output": {"Outputs": 0}})
    state, event, out = dp.parse_demand_event(raw)
    assert (state["shed"], event, out) == (8, "shed", 4)


def test_load_states_and_measurement():
    loads = dp.loads(STATE)
    assert [dp.load_label(load) for load in loads] == ["Carregador 1", "Carregador 2", "OUT 3", "Carregador 4"]
    assert [dp.load_state(STATE, load, 0b0111) for load in loads] == ["on", "on", "protected", "shed"]
    assert [dp.load_state(STATE, load, None) for load in loads][:2] == ["unknown", "unknown"]
    assert dp.measured_w(STATE, 2) is None and dp.measured_w(STATE, 0) == 7380
    assert dp.shed_count(STATE) == 1 and dp.managed_mask(STATE) == 0b1111
    assert dp.managed_mask({**STATE, "enabled": 0}) == 0


def test_load_off_for_excess():
    """Firmware 2.0.17b+: a load in the "over" mask (also in "shed") is off for excess."""
    loads = dp.loads(STATE)
    excess = {**STATE, "over": 8}
    assert dp.load_state(excess, loads[3], 0b0111) == dp.LOAD_EXCESS == "excess"
    assert dp.load_state(excess, loads[0], 0b0111) == "on"
    assert dp.shed_count(excess) == 1
    assert dp.LOAD_EXCESS in dp.LOAD_STATES


def test_switching_on_the_shed_load_goes_over_the_limit():
    projected, limit, risky = dp.projected_with(STATE, 4)
    # The load has no measurement yet (0 W): the registered 7.4 kW, weighted by what is left of the window.
    assert limit == 38000 and risky
    assert projected == pytest.approx(37600 + 7400 * (900 - 412) / 900)
    assert dp.projected_with(STATE, 9) is None


def test_configuration_helpers():
    config = STATE["config"]
    assert not dp.is_fixed_limit(config) and dp.start_on(config)
    assert dp.with_start(config, False)["start_on"] == 0 and config["start_on"] == 1
    fixed = {"limit_w": 20000, "loads": []}
    assert dp.is_fixed_limit(fixed) and dp.with_limit(fixed, 25000)["limit_w"] == 25000
    assert dp.start_on({}) is True
    assert dp.build_command(DEVICE, dp.READ, {}) == {"command": 35, "type": 2, "signature": DEVICE, "payload": {}}


# ------------------------------------------------------------------------------------------------ entities

async def _setup_with_demand(hass, publish):
    entry = MockConfigEntry(
        domain="smartcloudage",
        data={"devices": [{"device_id": DEVICE, "outputs": 4, "alias": "Bancada", "meters": []}]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # The probe asked command 35 in the background; the controller answers and the entry reloads.
    reads = [call for call in publish.call_args_list if '"command": 35' in call.args[2]]
    assert reads, "o controlador de demanda não foi consultado"
    async_fire_mqtt_message(hass, TOPIC, read_answer(STATE))
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done()
    assert hass.data["smartcloudage"][entry.entry_id]["demand"], "a integração não recarregou com a demanda"
    return entry


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_hora_certa_intermediate_period(hass, mqtt_mock, mock_mqtt_publish):
    """Hora Certa tariff (firmware 2.0.19i): the intermediate period is a known state."""
    await _setup_with_demand(hass, mock_mqtt_publish)
    async_fire_mqtt_message(hass, TOPIC, read_answer({**STATE, "period": "intermediate", "block": 1}))
    await hass.async_block_till_done()

    assert hass.states.get("sensor.smartcloudage_bancada_tariff_period").state == "intermediate"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_entities_follow_the_controller(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_demand(hass, mock_mqtt_publish)
    async_fire_mqtt_message(hass, TOPIC, read_answer(STATE))
    await hass.async_block_till_done()

    assert float(hass.states.get("sensor.smartcloudage_bancada_projected_demand").state) == pytest.approx(37.6)
    assert hass.states.get("sensor.smartcloudage_bancada_tariff_period").state == "peak"
    assert hass.states.get("sensor.smartcloudage_bancada_loads_shed").state == "1"
    assert hass.states.get("sensor.smartcloudage_bancada_carregador_4_estado").state == "shed"
    assert hass.states.get("sensor.smartcloudage_bancada_carregador_1_potencia").state == "7.38"
    assert hass.states.get("sensor.smartcloudage_bancada_out_3_potencia").state == "unavailable"
    assert hass.states.get("switch.smartcloudage_bancada_demand_control").state == "on"
    assert hass.states.get("switch.smartcloudage_bancada_staggered_start").state == "on"
    assert hass.states.get("binary_sensor.smartcloudage_bancada_demand_meter_fault").state == "off"
    # Green tariff: the limit comes from the contract, no fixed-limit number.
    assert hass.states.get("number.smartcloudage_bancada_demand_limit") is None

    # The firmware tells every action by itself.
    restored = {**STATE, "shed": 0, "override": 8}
    events = []
    hass.bus.async_listen("smartcloudage_demand", lambda event: events.append(event.data))
    async_fire_mqtt_message(hass, TOPIC, json.dumps(
        {"message": "DEMAND_STATUS", "event": "override", "out": 4, "status": restored, "ms": 1}))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.smartcloudage_bancada_carregador_4_estado").state == "override"
    assert events and events[-1]["load"] == "Carregador 4" and events[-1]["event"] == "override"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_switches_send_command_35(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_demand(hass, mock_mqtt_publish)
    async_fire_mqtt_message(hass, TOPIC, read_answer(STATE))  # first real reading: entities available
    await hass.async_block_till_done()
    mock_mqtt_publish.reset_mock()
    hass.async_create_task(hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.smartcloudage_bancada_staggered_start"}))
    await hass.async_block_till_done(wait_background_tasks=False)
    sent = [json.loads(call.args[2]) for call in mock_mqtt_publish.call_args_list if '"command": 35' in call.args[2]]
    sent = [message for message in sent if message["type"] == dp.WRITE]
    assert sent and sent[0]["type"] == dp.WRITE
    assert sent[0]["payload"]["demand"]["config"]["start_on"] == 0
    assert sent[0]["payload"]["demand"]["config"]["loads"] == STATE["config"]["loads"]
    async_fire_mqtt_message(hass, TOPIC, WRITE_OK)
    async_fire_mqtt_message(hass, TOPIC, read_answer(STATE))
    await hass.async_block_till_done()


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_switching_on_a_shed_load_warns_of_the_risk(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_demand(hass, mock_mqtt_publish)
    async_fire_mqtt_message(hass, TOPIC, json.dumps({"device": DEVICE, "Output": {"Outputs": 0b0111}}))
    await hass.async_block_till_done()
    out4 = hass.states.get("switch.bancada_output_4")
    assert out4.attributes["demand_managed"] is True
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.bancada_output_4"}, blocking=True)
    notes = [n for n in hass.data["persistent_notification"].values()
             if n["notification_id"].startswith("smartcloudage_demand_risk")]
    assert notes and "Carregador 4" in notes[0]["message"] and "38.0 kW" in notes[0]["message"]
