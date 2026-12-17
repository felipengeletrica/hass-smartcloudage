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
    mock_restore_cache_with_extra_data,
)

from custom_components.smartcloudage import schedule
from custom_components.smartcloudage import sensor as sensor_platform
from custom_components.smartcloudage.logbook import async_describe_events

DEVICE = "controller-01"
TOPIC = f"CloudAge/{DEVICE}/OutTopic/"
SENSOR = "sensor.bancada_ultimo_agendamento"
SENSOR_IR = "sensor.bancada_ultimo_agendamento_ir"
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


def frame(index, name="") -> str:
    """Answer to the command 36 "get" (infrared_schedule.cpp); index None = no such frame."""
    status = {"ok": False, "error": "not_found"} if index is None else {
        "index": index, "name": name, "brand": "", "button": "", "payload": {"mode": "raw"}}
    return json.dumps({"product": 1, "device": DEVICE, "response": {"type": 3, "command": 36, "status": status},
                       "signature": DEVICE, "req": DEVICE})


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(sensor_platform, "IR_NAME_TIMEOUT_S", 0.05)


# ------------------------------------------------------------------------------------------------ decoding

def test_output_schedule_is_numbered_as_in_the_sca_command():
    assert schedule.from_message(json.loads(spontaneous(TIMER, 5))) == {
        "type": "output", "schedule": 5, "name": "Portão", "action": "on", "outputs": [1, 3],
        "schedule_time": "07:30:00", "ok": True, "age_ms": 120}


def test_infrared_schedule_number_is_already_one_based():
    assert schedule.from_message(json.loads(infrared(ok=False))) == {
        "type": "infrared", "schedule": 2, "frame": 3, "name": None, "schedule_time": "18:05:09", "ok": False,
        "age_ms": 0}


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
    named = {**sent, "name": "Split · LG - Ligar"}
    assert schedule.describe(named, "pt-BR") == "Comando IR Split · LG - Ligar enviado pelo agendamento IR 2"
    assert schedule.describe(named, "en") == "IR command Split · LG - Ligar sent by IR schedule 2"


def test_frame_answers():
    assert schedule.frame_answer(json.loads(frame(3, "Ligar"))) == (3, "Ligar")
    assert schedule.frame_answer(json.loads(frame(3, " "))) == (3, None)
    assert schedule.frame_answer(json.loads(frame(None))) == (None, None)


@pytest.mark.parametrize("response", [
    None, 1, {"command": 36, "status": 1}, {"command": 36, "status": {"ok": True}}, {"command": 36, "status": []},
    {"command": 36, "status": {"index": "3", "name": "x"}}, {"command": 37, "status": {"index": 3, "name": "x"}},
])
def test_other_answers_are_not_frames(response):
    assert schedule.frame_answer({"response": response}) is None
    assert schedule.frame_answer(None) is None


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


def _answer_frames(hass, mock_mqtt_publish, *answers):
    """The controller answers the questions about IR frames; returns the questions."""
    asked, left = [], list(answers)

    async def publish(_hass, topic, payload, *_args, **_kwargs):
        command = json.loads(payload)
        if command["command"] == 36:
            asked.append((topic, command))
            if left:
                async_fire_mqtt_message(hass, TOPIC, left.pop(0))

    mock_mqtt_publish.side_effect = publish
    return asked


async def _fire_infrared(hass, *payloads):
    for payload in payloads:
        async_fire_mqtt_message(hass, TOPIC, payload)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_infrared_schedule(hass, mqtt_mock, mock_mqtt_publish):
    hass.config.language = "pt-BR"
    await _setup(hass)
    asked = _answer_frames(hass, mock_mqtt_publish, frame(3, "Split · LG - Ligar"))
    events = []
    hass.bus.async_listen(schedule.EVENT_SCHEDULE, lambda event: events.append(event.data))
    await _receive(hass, spontaneous("KeepAlive", 0b0001))
    await _fire_infrared(hass, infrared())
    assert asked == [(f"CloudAge/{DEVICE}", {"command": 36, "type": 2, "signature": DEVICE,
                                             "payload": {"action": "get", "index": 3}})]
    for entity_id in (SENSOR, SENSOR_IR):
        attributes = hass.states.get(entity_id).attributes
        assert attributes["type"] == "infrared"
        assert attributes["frame"] == 3
        assert attributes["name"] == "Split · LG - Ligar"
        assert attributes["ok"] is True
        assert "outputs" not in attributes
        assert attributes["description"] == "Comando IR Split · LG - Ligar enviado pelo agendamento IR 2"
    assert len(events) == 1 and events[0]["type"] == "infrared" and events[0]["name"] == "Split · LG - Ligar"
    # An IR schedule says nothing about the outputs.
    assert _output(hass, 1).state == "on"
    assert _output(hass, 1).attributes["activated_by"] is None

    # An output schedule does not replace the last IR one.
    await _receive(hass, spontaneous(TIMER, 0b0101))
    assert hass.states.get(SENSOR).attributes["type"] == "output"
    assert hass.states.get(SENSOR_IR).attributes["name"] == "Split · LG - Ligar"


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_infrared_schedule_without_the_frame_name(hass, mqtt_mock, mock_mqtt_publish):
    """No answer, frame deleted: the schedule is still told, with the last known name if there is one."""
    await _setup(hass)
    events = []
    hass.bus.async_listen(schedule.EVENT_SCHEDULE, lambda event: events.append(event.data))
    _answer_frames(hass, mock_mqtt_publish)
    await _fire_infrared(hass, infrared())
    assert hass.states.get(SENSOR_IR).attributes["description"] == "IR frame 3 sent by IR schedule 2"
    await _receive(hass, frame(3, "Ligar"))  # asked by the SCA Command
    await _fire_infrared(hass, infrared())
    _answer_frames(hass, mock_mqtt_publish, frame(None))
    await _fire_infrared(hass, infrared(ok=False))
    assert [(event["name"], event["ok"]) for event in events] == [(None, True), ("Ligar", True), ("Ligar", False)]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_two_infrared_schedules_at_the_same_second(hass, mqtt_mock, mock_mqtt_publish):
    await _setup(hass)
    events = []
    hass.bus.async_listen(schedule.EVENT_SCHEDULE, lambda event: events.append(event.data))
    asked = _answer_frames(hass, mock_mqtt_publish, frame(3, "Ligar"), frame(4, "Desligar"))
    await _fire_infrared(hass, infrared(), infrared(index=5, frame=4))
    assert [(event["schedule"], event["name"]) for event in events] == [(2, "Ligar"), (5, "Desligar")]
    assert [command["payload"]["index"] for _, command in asked] == [3, 4]


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_schedule_that_waited_does_not_hide_a_later_one(hass, mqtt_mock, mock_mqtt_publish):
    await _setup(hass)
    await _receive(hass, spontaneous(TIMER, 0b0101))
    await _receive(hass, spontaneous({**TIMER, "index": 9, "age_ms": 600_000}, 0b0101))
    assert hass.states.get(SENSOR).attributes["schedule"] == 5


@pytest.mark.parametrize("expected_lingering_timers", [True])
@pytest.mark.parametrize(("outputs", "origin"), [(0b0001, "schedule"), (0b0000, None)])
async def test_output_origin_survives_a_restart(hass, mqtt_mock, mock_mqtt_publish, outputs, origin):
    """Only while the output is still as the schedule left it."""
    mock_restore_cache_with_extra_data(hass, [(State("switch.bancada_output_1", "on"), {
        "state": True, "schedule": {"schedule": 5, "name": "Portão", "schedule_time": "07:30:00"}})])
    await _setup(hass)
    await _receive(hass, spontaneous("KeepAlive", outputs))
    await _receive(hass, spontaneous("KeepAlive", outputs))
    attributes = _output(hass, 1).attributes
    assert attributes["activated_by"] == origin
    assert attributes.get("schedule_name") == ("Portão" if origin else None)
    assert _output(hass, 2).attributes["activated_by"] is None
    # Changed later by other means.
    await _receive(hass, spontaneous("KeepAlive", outputs ^ 1))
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


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_output_origin_survives_reloads_before_the_controller_speaks(hass, mqtt_mock, mock_mqtt_publish):
    """Home Assistant reloads the entry again as soon as the demand controller answers."""
    await _setup(hass)
    await _receive(hass, spontaneous("KeepAlive", 0b0000))
    await _receive(hass, spontaneous(TIMER, 0b0101))
    entry = hass.config_entries.async_entries("smartcloudage")[0]
    for _ in range(2):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    await _receive(hass, spontaneous("KeepAlive", 0b0001))
    assert _output(hass, 1).attributes["activated_by"] == "schedule"
    assert _output(hass, 1).attributes["schedule_name"] == "Portão"
    assert _output(hass, 3).attributes["activated_by"] is None  # switched off meanwhile


def test_logbook_entry(hass):
    described = {}
    async_describe_events(hass, lambda domain, event, describe: described.update({event: describe}))
    hass.config.language = "pt-BR"
    fired = {"controller": "Bancada", **schedule.from_message({"message": TIMER})}

    class FakeEvent:
        data = fired

    assert described[schedule.EVENT_SCHEDULE](FakeEvent) == {
        "name": "SmartCloudAge Bancada", "message": "Saídas 1, 3 ligadas pelo agendamento 5 (Portão)"}
