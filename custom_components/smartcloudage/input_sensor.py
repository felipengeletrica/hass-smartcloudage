"""Alarm and contact sensors on the controller inputs (product manual 11.17).

An infrared alarm sensor (PIR) has a normally closed (NC) relay: closed at rest, open
on motion. Several NC sensors in series on one input form a zone: the loop opens when
any of them detects, and also when a wire breaks or a sensor loses power. NO contacts
(reed switches, push buttons) work the other way round.

The controller reports the raw level of the inputs in INPUT_STATUS (bit set = contact
closed), without the scenario "invert". This module turns that bit into the sensor
state: an NC sensor is ON (motion) when its bit is 0.

The state only arrives when an input changes (there is no command to read the inputs),
so the entity restores its last state after a Home Assistant restart.

Optionally the input scenario is written to the controller (command 15): "Sensor de
presença" with "Inverter" for NC contacts, so the siren or light on an output works
even without Home Assistant (SCA Command preset "Sensor de alarme NF").
"""

from __future__ import annotations

import json
import logging

from homeassistant.helpers import device_registry as dr

from .air_conditioner import DOMAIN, find_device
from .window import NUMBER_INPUTS, ScenarioClient, output_mask

_LOGGER = logging.getLogger(__name__)

CONTACT_NC = "nc"  # normally closed: alarm PIR, loop of sensors in series
CONTACT_NO = "no"  # normally open: reed switch, push button
CONTACTS = (CONTACT_NC, CONTACT_NO)

## Home Assistant binary sensor device classes offered in the form.
DEVICE_CLASSES = {
    "motion": "Movimento (sensor infravermelho)",
    "occupancy": "Presença",
    "door": "Porta",
    "window": "Janela",
    "opening": "Abertura",
    "tamper": "Violação (tamper)",
    "vibration": "Vibração",
    "smoke": "Fumaça",
    "moisture": "Vazamento de água",
    "safety": "Segurança",
    "problem": "Problema",
}
DEFAULT_DEVICE_CLASS = "motion"

SCENARIO_NOT_USED = 0
SCENARIO_PRESENCE = 3
## What the form does with the input scenario on the controller.
SCENARIO_KEEP = "keep"  # leave the scenario as it is (for example, set by the SCA Command)
SCENARIO_MONITOR = "monitor"  # write "Não usada": only Home Assistant reacts
SCENARIO_PRESENCE_OUTPUT = "presence"  # write "Sensor de presença" driving one output
SCENARIO_CHOICES = (SCENARIO_KEEP, SCENARIO_MONITOR, SCENARIO_PRESENCE_OUTPUT)

DEFAULT_TIME_S = 30  # SCA Command preset "Sensor de alarme NF"
MIN_TIME_S = 1
MAX_TIME_S = 86_400
DEFAULT_DEBOUNCE_MS = 100


def inputs_from_message(raw: str) -> int | None:
    """Raw input mask (bit 0 = IN 1, set = contact closed) of an INPUT_STATUS message, or None.

    Accepts "message" as an object (current firmware) or as a serialized JSON text (older firmware).
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    inner = data.get("message")
    if isinstance(inner, str) and inner.lstrip().startswith("{"):
        try:
            inner = json.loads(inner)
        except ValueError:
            return None
    if not isinstance(inner, dict) or str(inner.get("message", "")).upper() != "INPUT_STATUS":
        return None
    section = inner.get("Input")
    if not isinstance(section, dict):
        return None
    try:
        return int(section["Inputs"]) & 0xFFFF
    except (KeyError, TypeError, ValueError):
        return None


def sensor_active(mask: int, input_number: int, contact: str) -> bool:
    """Whether the sensor on @p input_number is triggered, from the raw input mask."""
    closed = bool(mask >> (int(input_number) - 1) & 1)
    return not closed if contact == CONTACT_NC else closed


## @brief Builds the scenario written for an alarm/contact sensor.
#  @param mode @ref SCENARIO_MONITOR or @ref SCENARIO_PRESENCE_OUTPUT.
#  @param previous Scenario read before (its debounce is kept), or None.
def sensor_scenario(input_number: int, contact: str, mode: str, output: int | None = None,
                    time_s: float = DEFAULT_TIME_S, previous: dict | None = None) -> dict:
    previous = previous or {}
    if mode == SCENARIO_PRESENCE_OUTPUT:
        if not output:
            raise ValueError("the presence scenario needs an output")
        return {
            "index": int(input_number),
            "output": output_mask(int(output)),
            "type": SCENARIO_PRESENCE,
            "time_ms": int(min(MAX_TIME_S, max(MIN_TIME_S, float(time_s))) * 1000),
            "debounce": DEFAULT_DEBOUNCE_MS,
            "invert": 1 if contact == CONTACT_NC else 0,
        }
    return {
        "index": int(input_number),
        "output": 0,
        "type": SCENARIO_NOT_USED,
        "time_ms": 0,
        "debounce": int(previous.get("debounce", DEFAULT_DEBOUNCE_MS) or DEFAULT_DEBOUNCE_MS),
        "invert": 0,
    }


## @brief Writes the input scenario of a sensor and reads it back.
#  @return None when saved, or an error key for the form.
async def async_write_sensor_scenario(client: ScenarioClient, input_number: int, contact: str, mode: str,
                                      output: int | None = None, time_s: float = DEFAULT_TIME_S) -> str | None:
    answered, previous = await client.async_read(int(input_number))
    if not answered:
        return "controller_no_response"
    scenario = sensor_scenario(input_number, contact, mode, output, time_s, previous)
    if not await client.async_write(scenario):
        return "sensor_write_failed"
    answered, stored = await client.async_read(int(input_number))
    if not answered:
        return "controller_no_response"
    if int((stored or {}).get("type", -1)) != scenario["type"]:
        return "sensor_write_failed"
    return None


## @brief One alarm or contact sensor on a controller input.
class InputSensor:
    """Configuration of a sensor wired to one input (one zone when several are in series)."""

    def __init__(self, hass, device_id: str, alias: str, config: dict) -> None:
        self.hass = hass
        self.device_id = device_id
        self.alias = alias
        self.sensor_id = config["id"]
        self.name = config["name"]
        self.input = int(config["input"])
        if not 1 <= self.input <= NUMBER_INPUTS:
            raise ValueError(f"input {self.input} out of range")
        contact = config.get("contact", CONTACT_NC)
        self.contact = contact if contact in CONTACTS else CONTACT_NC
        device_class = config.get("device_class", DEFAULT_DEVICE_CLASS)
        self.device_class = device_class if device_class in DEVICE_CLASSES else DEFAULT_DEVICE_CLASS
        self.sensors_in_series = max(1, int(config.get("count", 1) or 1))

    @property
    def unique_id(self) -> str:
        return f"smartcloudage_{self.device_id}_input_{self.sensor_id}"

    @property
    def device_info(self) -> dict:
        contact = "NF" if self.contact == CONTACT_NC else "NA"
        return {
            "identifiers": {(DOMAIN, f"{self.device_id}_input_{self.sensor_id}")},
            "name": self.name,
            "manufacturer": "SmartCloudAge",
            "model": f"{DEVICE_CLASSES[self.device_class]} · IN {self.input} · contato {contact}",
        }

    def is_on(self, mask: int) -> bool:
        return sensor_active(mask, self.input, self.contact)

    ## @brief Shows the sensor under its controller in the device registry.
    def link_to_controller(self, device_entry_id: str | None, config_entry_id: str | None) -> None:
        if not device_entry_id or not config_entry_id:
            return
        registry = dr.async_get(self.hass)
        controller = find_device(self.hass, config_entry_id, self.device_id)
        device = registry.async_get(device_entry_id)
        if controller is not None and device is not None and device.via_device_id != controller.id:
            registry.async_update_device(device.id, via_device_id=controller.id)


## @brief Builds the input sensors of every controller.
def build_input_sensors(hass, devices: list[dict]) -> list[InputSensor]:
    sensors: list[InputSensor] = []
    for device in devices:
        device_id = device.get("device_id")
        if not device_id:
            continue
        alias = device.get("alias") or device_id
        for config in device.get("input_sensors") or []:
            try:
                sensors.append(InputSensor(hass, device_id, alias, config))
            except (KeyError, ValueError, TypeError) as err:
                _LOGGER.error("Invalid input sensor configuration %s: %s", config, err)
    return sensors
