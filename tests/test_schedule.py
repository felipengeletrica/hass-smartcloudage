"""Schedules that fired on the controller: decoding, sensor, event, logbook and output origin."""

from __future__ import annotations

from datetime import timedelta
import json

from homeassistant.core import State
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    mock_restore_cache,
)

from custom_components.smartcloudage import schedule
from custom_components.smartcloudage.logbook import async_describe_events

DEVICE = "controller-01"
TOPIC = f"CloudAge/{DEVICE}/OutTopic/"
SENSOR = "sensor.bancada_ultimo_agendamento"
TIMER = {"message": "TIMER_EXECUTE", "index": 4, "name": "Portão", "action": "on", "outputs": 0b0101,
         "hour": 7, "minute": 30, "second": 0, "age_ms": 120}


def spontaneous(message, outputs: int) -> str:
    """Spontaneous message in the firmware envelope."""
    return json.dumps({"product": 1, "firmware": "2.0.21c", "device": DEVICE, "Wifi_db": "-50", "uptime": 10,
                       "Output": {"Outputs": outputs}, "message": message})


def infrared(**extra) -> str:
    """ir_schedule_execute exactly as the firmware builds it (infrared_schedule.cpp)."""
    status = {"event": "ir_schedule_execute", "index": 2, "frame": 3, "ok": True,
              "hour": 18, "minute": 5, "second": 9, **extra}
    return json.dumps({"product": 1, "protocol": "0.4.3", "serial": "X", "device": DEVICE,
                       "response": {"type": 3, "command": 37, "status": status}, "signature": DEVICE})


# ------------------------------------------------------------------------------------------------ decoding

def test_output_schedule_is_numbered_as_in_the_sca_command():
    assert schedule.from_message(json.loads(spontaneous(TIMER, 5))) == {
        "type": "output", "schedule": 5, "name": "Portão", "action": "on", "outputs": [1, 3],
        "schedule_time": "07:30:00", "ok": True, "age_ms": 120}


def test_infrared_schedule_number_is_already_one_based():
    assert schedule.from_message(json.loads(infrared(ok=False))) == {
        "type": "infrared", "schedule": 2, "frame": 3, "schedule_time": "18:05:09", "ok": False, "age_ms": 0}


@pytest.mark.parametrize("data", [
    None, [], {}, {"message": "KeepAlive"}, {"message": {"message": "OUTPUT_STATUS", "Output": {"Outputs": 1}}},
    {"message": {"message": "TIMER_EXECUTE"}}, {"message": {**TIMER, "outputs": "x"}},
    {"response": {"type": 3, "command": 37, "status": 1}},
    {"response": {"type": 3, "command": 37, "status": {"ok": True}}},
    {"response": {"type": 3, "command": 32, "status": {"event": "ir_schedule_execute"}}},
])
def test_other_messages_are_not_schedules(data):
    assert schedule.from_message(data) is None


def test_descriptions():
    timer = schedule.from_message({"message": TIMER})
    single = schedule.from_message({"message": {**TIMER, "outputs": 4, "action": "off", "name": ""}})
    sent = schedule.from_message(json.loads(infrared()))
    failed = schedule.from_message(json.loads(infrared(ok=False)))
    assert schedule.describe(timer, "pt-BR") == "Saídas 1, 3 ligadas pelo agendamento 5 (Portão)"
    assert schedule.describe(single, "pt-BR") == "Saída 3 desligada pelo agendamento 5"
    assert schedule.describe(sent, "pt-BR") == "Quadro IR 3 enviado pelo agendamento IR 2"
    assert schedule.describe(failed, "pt-BR") == "Quadro IR 3 não enviado pelo agendamento IR 2"
    assert schedule.describe(timer, "en") == "Outputs 1, 3 turned on by schedule 5 (Portão)"
    assert schedule.describe(single) == "Output 3 turned off by schedule 5"
    assert schedule.describe(sent, "en") == "IR frame 3 sent by IR schedule 2"


# ------------------------------------------------------------------------------------------------ entities

async def _setup(hass):
    entry = MockConfigEntry(
        domain="smartcloudage",
        data={"devices": [{"device_id": DEVICE, "outputs": 4, "alias": "Bancada", "meters": []}]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _receive(hass, payload):
    async_fire_mqtt_message(hass, TOPIC, payload)
    await hass.async_block_till_done()


def _output(hass, number):
    return hass.states.get(f"switch.bancada_output_{number}")


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_output_schedule_reaches_sensor_event_and_outputs(hass, mqtt_mock, mock_mqtt_publish):
    hass.config.language = "pt-BR"
    await _setup(hass)
    events = []
    hass.bus.async_listen(schedule.EVENT_SCHEDULE, lambda event: events.append(event.data))
    assert hass.states.get(SENSOR).state == "unknown"

    await _receive(hass, spontaneous("KeepAlive", 0b0010))
    assert _output(hass, 2).attributes["activated_by"] is None

    await _receive(hass, spontaneous(TIMER, 0b0111))
    sensor = hass.states.get(SENSOR)
    assert abs(dt_util.utcnow() - dt_util.parse_datetime(sensor.state)) < timedelta(seconds=10)
    assert sensor.attributes["type"] == "output"
    assert sensor.attributes["schedule"] == 5
    assert sensor.attributes["outputs"] == [1, 3]
    assert sensor.attributes["description"] == "Saídas 1, 3 ligadas pelo agendamento 5 (Portão)"
    assert len(events) == 1  # once, although the switches listen on two overlapping topics
    assert events[0]["controller"] == "Bancada" and events[0]["action"] == "on"

    assert _output(hass, 1).state == "on"
    assert _output(hass, 1).attributes["activated_by"] == "schedule"
    assert _output(hass, 1).attributes["schedule"] == 5
    assert _output(hass, 1).attributes["schedule_name"] == "Portão"
    assert _output(hass, 2).attributes["activated_by"] is None  # on, but not by the schedule

    # The OUTPUT_STATUS that follows keeps the origin; a later change by other means clears it.
    await _receive(hass, spontaneous({"message": "OUTPUT_STATUS", "Output": {"Outputs": 7}, "ms": 1}, 0b0111))
    assert _output(hass, 1).attributes["activated_by"] == "schedule"
    await _receive(hass, spontaneous("KeepAlive", 0b0110))
    assert _output(hass, 1).state == "off"
    assert _output(hass, 1).attributes["activated_by"] is None
    assert "schedule" not in _output(hass, 1).attributes
    assert _output(hass, 3).attributes["activated_by"] == "schedule"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_output_status_before_the_schedule_message(hass, mqtt_mock, mock_mqtt_publish):
    """The order of the two messages is not guaranteed."""
    await _setup(hass)
    await _receive(hass, spontaneous({"message": "OUTPUT_STATUS", "Output": {"Outputs": 5}, "ms": 1}, 0b0101))
    assert _output(hass, 1).attributes["activated_by"] is None
    await _receive(hass, spontaneous(TIMER, 0b0101))
    assert _output(hass, 1).attributes["activated_by"] == "schedule"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_delayed_schedule_keeps_its_time_and_does_not_claim_later_changes(hass, mqtt_mock, mock_mqtt_publish):
    """Fired one hour ago with the broker offline; output 1 was switched off by hand since."""
    await _setup(hass)
    await _receive(hass, spontaneous({**TIMER, "age_ms": 3_600_000}, 0b0100))
    age = dt_util.utcnow() - dt_util.parse_datetime(hass.states.get(SENSOR).state)
    assert timedelta(minutes=59) < age < timedelta(minutes=61)
    assert _output(hass, 1).attributes["activated_by"] is None
    assert _output(hass, 3).attributes["activated_by"] == "schedule"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_infrared_schedule(hass, mqtt_mock, mock_mqtt_publish):
    await _setup(hass)
    events = []
    hass.bus.async_listen(schedule.EVENT_SCHEDULE, lambda event: events.append(event.data))
    await _receive(hass, spontaneous("KeepAlive", 0b0001))
    await _receive(hass, infrared(ok=False))
    sensor = hass.states.get(SENSOR)
    assert sensor.attributes["type"] == "infrared"
    assert sensor.attributes["frame"] == 3
    assert sensor.attributes["ok"] is False
    assert "outputs" not in sensor.attributes
    assert len(events) == 1 and events[0]["type"] == "infrared"
    # An IR schedule says nothing about the outputs.
    assert _output(hass, 1).state == "on"
    assert _output(hass, 1).attributes["activated_by"] is None


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_last_schedule_survives_a_restart(hass, mqtt_mock, mock_mqtt_publish):
    when = "2026-12-17T10:30:00+00:00"
    mock_restore_cache(hass, [State(SENSOR, when, {
        "type": "infrared", "schedule": 2, "frame": 3, "ok": True, "schedule_time": "07:30:00"})])
    await _setup(hass)
    sensor = hass.states.get(SENSOR)
    assert sensor.state == when
    assert sensor.attributes["description"] == "IR frame 3 sent by IR schedule 2"


def test_logbook_entry(hass):
    described = {}
    async_describe_events(hass, lambda domain, event, describe: described.update({event: describe}))
    hass.config.language = "pt-BR"
    fired = {"controller": "Bancada", **schedule.from_message({"message": TIMER})}

    class FakeEvent:
        data = fired

    assert described[schedule.EVENT_SCHEDULE](FakeEvent) == {
        "name": "SmartCloudAge Bancada", "message": "Saídas 1, 3 ligadas pelo agendamento 5 (Portão)"}
