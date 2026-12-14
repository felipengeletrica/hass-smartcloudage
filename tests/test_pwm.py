"""PWM dimmer (firmware command 38, 2.0.19j): protocol helpers and the lights/conflict sensors."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.smartcloudage import pwm_protocol as pp


@pytest.fixture(autouse=True)
def fast_requests():
    """Nobody answers most requests here: do not wait the real timeouts."""
    with patch("custom_components.smartcloudage.pwm.REQUEST_TIMEOUT_S", 0.3), \
            patch("custom_components.smartcloudage.demand.REQUEST_TIMEOUT_S", 0.3):
        yield


DEVICE = "controller-01"
TOPIC = f"CloudAge/{DEVICE}/OutTopic/"


def ch(number, mode="dimmer", owner="dimmer", on=1, level=40, conflict="", ir_frames=None, ir_refused=0, reboot=0):
    return {"ch": number, "gpio": 26 if number == 1 else 23, "mode": mode, "owner": owner, "on": on,
            "level": level, "now": level if on else 0, "duty": 400 if on else 0, "fading": 0, "restore": 1,
            "reboot": reboot, "conflict": conflict, "ir_refused": ir_refused, "ir_frames": ir_frames or []}


STATE = {"freq_hz": 2000, "res_bits": 12, "duty_max": 4095, "curve": "cie",
         "ch": [ch(1), ch(2, mode="off", owner="free", on=0, level=0, ir_frames=[3, 7])]}


def answer(state: dict, ok=1, error="", reboot=0) -> str:
    """Command-38 answer exactly as the firmware builds it (valid JSON, status object)."""
    status = {"ok": ok, "error": error, "reboot": reboot, **state}
    return json.dumps({"product": 1, "protocol": "0.4.3", "serial": "8C4B14B274FC", "device": DEVICE,
                       "response": {"type": 3, "command": 38, "status": status}, "signature": DEVICE})


# ------------------------------------------------------------------------------------------------ protocol

def test_answer_is_parsed():
    state = pp.parse_response(answer(STATE))
    assert state["freq_hz"] == 2000
    assert pp.dimmer_channels(state) == [1]
    assert pp.channel(state, 2)["ir_frames"] == [3, 7]
    assert pp.is_supported(state)


def test_other_commands_are_ignored():
    assert pp.parse_response('{"response":{"type":3,"command":35,"status":"{"x":1}"}}') is None
    assert pp.parse_response('{"response":{"type":3,"command":38,"status":1}}') is None
    assert pp.parse_response('{"message":"KeepAlive"}') is None
    assert pp.parse_response("not json command 38") is None


def test_brightness_conversion():
    assert pp.level_to_brightness(0) == 0
    assert pp.level_to_brightness(100) == 255
    assert pp.level_to_brightness(50) == 128
    assert pp.brightness_to_level(0) == 0
    assert pp.brightness_to_level(1) == 1  # never rounds a lit light down to off
    assert pp.brightness_to_level(255) == 100
    assert pp.brightness_to_level(128) == 50


def test_payloads():
    assert pp.turn_on_payload(1) == {"channel": 1, "on": 1, "fade_ms": 0}
    assert pp.turn_on_payload(2, 255, 1.5) == {"channel": 2, "level": 100, "fade_ms": 1500}
    assert pp.turn_off_payload(1, 2) == {"channel": 1, "on": 0, "fade_ms": 2000}
    assert pp.fade_ms(120) == 60000  # firmware limit
    assert pp.build_command(DEVICE, pp.READ, {}) == {"command": 38, "type": 2, "signature": DEVICE, "payload": {}}


def test_conflict_and_control():
    assert pp.controllable(ch(1))
    assert not pp.controllable(ch(1, owner="ir", reboot=1, conflict="ir_owned"))
    assert not pp.controllable(ch(2, mode="off", owner="free"))
    assert pp.conflict(ch(1, conflict="ir_frames")) == pp.CONFLICT_IR_FRAMES
    assert pp.conflict(None) == ""


# ------------------------------------------------------------------------------------------------ entities

async def _setup_with_pwm(hass, publish, state=STATE):
    entry = MockConfigEntry(
        domain="smartcloudage",
        data={"devices": [{"device_id": DEVICE, "outputs": 4, "alias": "Bancada", "meters": []}]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reads = [call for call in publish.call_args_list if '"command": 38' in call.args[2]]
    assert reads, "o brilho PWM não foi consultado"
    async_fire_mqtt_message(hass, TOPIC, answer(state))
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done()
    assert hass.data["smartcloudage"][entry.entry_id]["pwm"], "a integração não recarregou com o brilho PWM"
    async_fire_mqtt_message(hass, TOPIC, answer(state))  # first reading after the reload
    await hass.async_block_till_done()
    return entry


def _entity(hass, domain, key):
    entity_id = er.async_get(hass).async_get_entity_id(domain, "smartcloudage", f"smartcloudage_{DEVICE}_pwm{key}")
    assert entity_id, f"{domain} {key} não foi criada"
    return entity_id


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_light_per_dimmer_output(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_pwm(hass, mock_mqtt_publish)
    light = hass.states.get(_entity(hass, "light", "1_light"))
    assert light.state == "on"
    assert light.attributes["brightness"] == 102  # 40 %
    assert light.attributes["gpio"] == 26
    assert light.attributes["conflict"] is None
    # The free output (IR) gets no light.
    assert er.async_get(hass).async_get_entity_id("light", "smartcloudage", f"smartcloudage_{DEVICE}_pwm2_light") is None
    assert hass.states.get(_entity(hass, "binary_sensor", "1_conflict")).state == "off"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_turn_on_sends_level_and_transition(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_pwm(hass, mock_mqtt_publish)
    entity_id = _entity(hass, "light", "1_light")
    mock_mqtt_publish.reset_mock()
    hass.async_create_task(hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id, "brightness": 255, "transition": 2}))
    await hass.async_block_till_done(wait_background_tasks=False)
    sent = [json.loads(call.args[2]) for call in mock_mqtt_publish.call_args_list if '"command": 38' in call.args[2]]
    writes = [m for m in sent if m["type"] == pp.WRITE]
    assert writes and writes[0]["payload"] == {"channel": 1, "level": 100, "fade_ms": 2000}
    lit = {**STATE, "ch": [ch(1, level=100), STATE["ch"][1]]}
    async_fire_mqtt_message(hass, TOPIC, answer(lit))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["brightness"] == 255


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_conflict_is_signalled(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_pwm(hass, mock_mqtt_publish)
    light_id = _entity(hass, "light", "1_light")
    sensor_id = _entity(hass, "binary_sensor", "1_conflict")

    # Saved IR frames on the dimmer GPIO: problem on, frames listed, light still usable.
    frames = {**STATE, "ch": [ch(1, conflict="ir_frames", ir_frames=[5]), STATE["ch"][1]]}
    async_fire_mqtt_message(hass, TOPIC, answer(frames))
    await hass.async_block_till_done()
    sensor = hass.states.get(sensor_id)
    assert sensor.state == "on"
    assert sensor.attributes["conflict"] == "ir_frames"
    assert sensor.attributes["ir_frames"] == [5]
    assert hass.states.get(light_id).state == "on"

    # The IR took the output since the boot: dimmer after a reboot, the light cannot be used meanwhile.
    owned = {**STATE, "ch": [ch(1, owner="ir", reboot=1, conflict="ir_owned"), STATE["ch"][1]]}
    async_fire_mqtt_message(hass, TOPIC, answer(owned))
    await hass.async_block_till_done()
    assert hass.states.get(light_id).state == "unavailable"
    assert hass.states.get(sensor_id).attributes["reboot_pending"] is True

    # A refused WRITE shows the board's code.
    async_fire_mqtt_message(hass, TOPIC, answer(owned, ok=0, error="ir_owned"))
    await hass.async_block_till_done()


def test_status_text_asks_to_configure_first():
    free = {**STATE, "ch": [ch(1, mode="off", owner="free"), ch(2, mode="off", owner="free")]}
    text = pp.status_text(free, {}, [], pt=True)
    assert "PWM1 (GPIO 26): livre" in text and "PWM2 (GPIO 23): livre" in text
    assert "Nenhuma saída está em modo Brilho" in text and "Usar como brilho" in text
    assert "24 V e 500 mA" in text
    assert "No output is in brightness mode" in pp.status_text(free, {}, [], pt=False)


def test_status_text_lists_lights_and_conflicts():
    text = pp.status_text(STATE, {1: "light.fita"}, [], pt=True)
    assert "PWM1 (GPIO 26): modo Brilho, 40 %, luz light.fita" in text
    assert "Nenhuma saída" not in text
    conflicted = {**STATE, "ch": [ch(1, conflict="ir_frames"), STATE["ch"][1]]}
    assert "conflito com o infravermelho: ir_frames" in pp.status_text(conflicted, {1: "light.fita"}, [], pt=True)
    assert "criando a luz agora" in pp.status_text(STATE, {1: None}, [1], pt=True)
    assert "não respondeu" in pp.status_text(None, {}, [], pt=True)


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_led_strip_menu_item_always_shown(hass, mqtt_mock, mock_mqtt_publish):
    entry = await _setup_with_pwm(hass, mock_mqtt_publish)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "led_strip" in result["menu_options"]
    with patch("custom_components.smartcloudage.pwm.PwmController.async_refresh", AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "led_strip"})
    assert result["type"] == "form" and result["step_id"] == "led_strip"
    status = result["description_placeholders"]["status"]
    assert "PWM1 (GPIO 26)" in status and _entity(hass, "light", "1_light") in status
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "menu"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_output_leaving_dimmer_mode_drops_its_entities(hass, mqtt_mock, mock_mqtt_publish):
    await _setup_with_pwm(hass, mock_mqtt_publish)
    _entity(hass, "light", "1_light")
    free = {**STATE, "ch": [ch(1, mode="off", owner="free", on=0, level=0), STATE["ch"][1]]}
    async_fire_mqtt_message(hass, TOPIC, answer(free))  # layout changed: reload
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("light", "smartcloudage", f"smartcloudage_{DEVICE}_pwm1_light") is None
    assert registry.async_get_entity_id("binary_sensor", "smartcloudage", f"smartcloudage_{DEVICE}_pwm1_conflict") is None
