"""Gestures of the dimmer and scene inputs: decoding, event and logbook."""

from __future__ import annotations

import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.smartcloudage import input_event
from custom_components.smartcloudage.logbook import async_describe_events

DEVICE = "controller-01"
TOPIC = f"CloudAge/{DEVICE}/OutTopic/"
GESTURE = {"message": "INPUT_EVENT", "input": 3, "event": "double", "type": 10, "pwm": 1, "on": 1,
           "level": 100, "age_ms": 40}


def spontaneous(message) -> str:
    """INPUT_EVENT exactly as the firmware sends it (dimmer_input.cpp, SpontaneousMessageRaw)."""
    return json.dumps({"product": 1, "firmware": "2.0.22a", "device": DEVICE, "Wifi_db": "-50", "uptime": 10,
                       "message": message})


# ------------------------------------------------------------------------------------------------ decoding

def test_gesture_is_decoded():
    assert input_event.from_message(json.loads(spontaneous(GESTURE))) == {
        "input": 3, "gesture": "double", "mode": "dimmer", "pwm": [1], "on": True, "level": 100, "age_ms": 40}


def test_scene_button_and_both_channels():
    scene = input_event.from_message({"message": {**GESTURE, "type": 13, "pwm": 0, "on": 0, "level": 0,
                                                  "event": "long_start"}})
    assert scene["mode"] == "button_events" and scene["pwm"] == [] and scene["gesture"] == "long_start"
    both = input_event.from_message({"message": {**GESTURE, "type": 11, "pwm": 3}})
    assert both["mode"] == "dimmer_pair" and both["pwm"] == [1, 2]


@pytest.mark.parametrize("data", [
    None, 1, {}, {"message": "INPUT_EVENT"}, {"message": {"message": "TIMER_EXECUTE"}},
    {"message": {**GESTURE, "event": "triple"}}, {"message": {**GESTURE, "input": "x"}},
    {"message": {k: v for k, v in GESTURE.items() if k != "input"}},
])
def test_other_messages_are_not_gestures(data):
    assert input_event.from_message(data) is None


def test_describe():
    item = input_event.from_message({"message": GESTURE})
    assert input_event.describe(item, "pt-BR") == "Entrada 3: toque duplo (PWM1 100 %)"
    assert input_event.describe(item, "en") == "Input 3: double press (PWM1 100 %)"
    off = input_event.from_message({"message": {**GESTURE, "event": "single", "on": 0, "pwm": 3}})
    assert input_event.describe(off, "pt-BR") == "Entrada 3: toque (PWM1 + PWM2 desligado)"
    scene = input_event.from_message({"message": {**GESTURE, "type": 13, "pwm": 0, "event": "long_end"}})
    assert input_event.describe(scene, "en") == "Input 3: release"


# ------------------------------------------------------------------------------------------------ event

@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_gesture_reaches_the_bus(hass, mqtt_mock, mock_mqtt_publish):
    entry = MockConfigEntry(
        domain="smartcloudage",
        data={"devices": [{"device_id": DEVICE, "outputs": 4, "alias": "Bancada", "meters": []}]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    events = []
    hass.bus.async_listen(input_event.EVENT_INPUT, lambda event: events.append(event.data))

    async_fire_mqtt_message(hass, TOPIC, spontaneous(GESTURE))
    await hass.async_block_till_done()

    assert events == [{"device_id": DEVICE, "controller": "Bancada", "input": 3, "gesture": "double",
                       "mode": "dimmer", "pwm": [1], "on": True, "level": 100, "age_ms": 40}]


def test_logbook_entry(hass):
    described = {}
    async_describe_events(hass, lambda domain, event, describe: described.update({event: describe}))
    hass.config.language = "pt-BR"

    class FakeEvent:
        data = {"controller": "Bancada", **input_event.from_message({"message": GESTURE})}

    assert described[input_event.EVENT_INPUT](FakeEvent) == {
        "name": "SmartCloudAge Bancada", "message": "Entrada 3: toque duplo (PWM1 100 %)"}
