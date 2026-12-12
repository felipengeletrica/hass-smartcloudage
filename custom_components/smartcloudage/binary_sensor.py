"""Alarm and contact sensors on the controller inputs, as binary sensors.

The state comes from INPUT_STATUS (raw level of the inputs). An NC sensor, such as an
infrared alarm sensor or a loop of them in series, is ON when its contact opens.
"""

from __future__ import annotations

import logging

from homeassistant.components import mqtt
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import STATE_ON
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity

from .air_conditioner import DOMAIN
from .input_sensor import CONTACT_NC, InputSensor, inputs_from_message
from .demand import DemandEntity
from . import pwm_protocol as pp
from .pwm import PwmEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities):
    """Create the input sensors."""
    sensors = hass.data[DOMAIN][entry.entry_id].get("input_sensors", [])
    entities = [SmartCloudAgeInputSensor(sensor) for sensor in sensors]
    demand = hass.data[DOMAIN][entry.entry_id].get("demand", {})
    entities.extend(DemandFaultSensor(controller) for controller in demand.values())
    pwm = hass.data[DOMAIN][entry.entry_id].get("pwm", {})
    entities.extend(
        PwmConflictSensor(controller, number)
        for controller in pwm.values()
        for number in pp.dimmer_channels(controller.state)
    )
    async_add_entities(entities)


class SmartCloudAgeInputSensor(BinarySensorEntity, RestoreEntity):
    """Sensor (or zone of sensors in series) wired to one controller input."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(self, sensor: InputSensor) -> None:
        self.sensor = sensor
        self._attr_unique_id = f"{sensor.unique_id}_binary"
        self._attr_device_info = sensor.device_info
        self._attr_device_class = BinarySensorDeviceClass(sensor.device_class)
        self._attr_is_on: bool | None = None
        self._raw_closed: bool | None = None

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "input": self.sensor.input,
            "contact": "NF" if self.sensor.contact == CONTACT_NC else "NA",
            "sensors_in_series": self.sensor.sensors_in_series,
            "contact_closed": self._raw_closed,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        entry = self.registry_entry
        self.sensor.link_to_controller(
            entry.device_id if entry else None, entry.config_entry_id if entry else None
        )
        # The controller only reports the inputs when one changes: keep the last state meanwhile.
        if (last := await self.async_get_last_state()) is not None and last.state in (STATE_ON, "off"):
            self._attr_is_on = last.state == STATE_ON
            closed = last.attributes.get("contact_closed")
            self._raw_closed = closed if isinstance(closed, bool) else None
        self.async_on_remove(
            await mqtt.async_subscribe(self.hass, f"+/{self.sensor.device_id}/#", self._message_received, 0)
        )

    async def _message_received(self, msg) -> None:
        raw = msg.payload.decode("utf-8", "replace") if isinstance(msg.payload, bytes) else str(msg.payload)
        mask = inputs_from_message(raw)
        if mask is not None:
            self.apply_inputs(mask)

    ## @brief Applies the raw input mask reported by the controller.
    @callback
    def apply_inputs(self, mask: int) -> None:
        self._raw_closed = bool(mask >> (self.sensor.input - 1) & 1)
        self._attr_is_on = self.sensor.is_on(mask)
        if self.hass is not None:
            self.async_write_ha_state()


class DemandFaultSensor(DemandEntity, BinarySensorEntity):
    """Meter fault of the demand controller: a main meter without pulses for longer than allowed."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "demand_fault"

    def __init__(self, controller) -> None:
        self._init_demand(controller, "fault")

    @property
    def is_on(self):
        return bool(int((self.controller.state or {}).get("fault", 0)))


class PwmConflictSensor(PwmEntity, BinarySensorEntity):
    """IR x dimmer conflict of a PWM output (firmware 2.0.19j): on while the board reports one.

    ``conflict`` is the worst case: ``ir_owned`` (the IR took the output since the boot, dimmer after a
    reboot), ``ir_frames`` (saved IR frames use the GPIO and no longer transmit) or ``ir_refused`` (IR
    transmissions refused on it since the boot, code -13).
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "pwm_conflict"

    def __init__(self, controller, number: int) -> None:
        self._init_pwm(controller, number, "conflict")

    @property
    def available(self) -> bool:
        return self.controller.available and self.ch is not None

    @property
    def is_on(self) -> bool:
        return bool(pp.conflict(self.ch))

    @property
    def extra_state_attributes(self) -> dict:
        ch = self.ch or {}
        return {
            "conflict": pp.conflict(ch) or None,
            "gpio": ch.get("gpio"),
            "ir_frames": ch.get("ir_frames") or [],
            "ir_refused": ch.get("ir_refused", 0),
            "reboot_pending": bool(ch.get("reboot")),
        }
