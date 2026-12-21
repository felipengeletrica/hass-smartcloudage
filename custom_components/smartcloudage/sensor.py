"""Pulse counter sensors for SmartCloudAge controllers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import logging
from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower, UnitOfTime, UnitOfVolume
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .air_conditioner import is_ir_response
from . import cbit
from . import demand_protocol as dp
from . import input_event, schedule
from .demand import DemandEntity
from .window import is_scenario_response

DOMAIN = "smartcloudage"
_LOGGER = logging.getLogger(__name__)

DEVICE_CLASSES = {
    "water": SensorDeviceClass.WATER,
    "gas": SensorDeviceClass.GAS,
    "energy": SensorDeviceClass.ENERGY,
}

NATIVE_UNITS = {
    "water": UnitOfVolume.CUBIC_METERS,
    "gas": UnitOfVolume.CUBIC_METERS,
    "energy": UnitOfEnergy.KILO_WATT_HOUR,
}

## @brief Rebuilds a pulse counter from a PULSE_SENSOR item.
#  @param lsb Low 32 bits of the counter ("lsb").
#  @param msb High 32 bits of the counter ("msb").
#  @return Counter value: msb * 2^32 + lsb.
#
#  The firmware keeps a 64-bit counter and splits it into two 32-bit halves.
#  Masking the halves to 16 bits made the reading wrap after 65535 pulses.
def decode_pulse_count(lsb: Any, msb: Any) -> int:
    """Combine the 32-bit halves of a firmware pulse counter."""
    return ((int(msb) & 0xFFFFFFFF) << 32) | (int(lsb) & 0xFFFFFFFF)


## Wait for the name of the IR frame of a schedule; without it, the number is shown.
IR_NAME_TIMEOUT_S = 3

RSSI_WARNING_DBM = -75
RSSI_CRITICAL_DBM = -85


## @brief Classifies a Wi-Fi RSSI measurement.
#  @param rssi Received signal strength in dBm.
#  @return One of @c critical, @c poor, @c fair or @c good.
def classify_rssi(rssi: int) -> str:
    """Classify Wi-Fi signal strength for diagnostics and alarms."""
    if rssi <= RSSI_CRITICAL_DBM:
        return "critical"
    if rssi <= RSSI_WARNING_DBM:
        return "poor"
    if rssi <= -67:
        return "fair"
    return "good"


## @brief Finds the first numeric telemetry value under a known firmware key.
#  @param data Decoded MQTT payload.
#  @param keys Candidate keys in priority order.
#  @return Parsed numeric value, or @c None when no valid value exists.
def _first_numeric(data: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    """Return the first numeric telemetry value matching any known firmware key."""
    for key in keys:
        value = data.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


## @brief Creates pulse-counter and diagnostic sensor entities.
#  @param hass Active Home Assistant instance.
#  @param entry SmartCloudAge configuration entry.
#  @param async_add_entities Callback used to register entities.
async def async_setup_entry(hass, entry, async_add_entities):
    """Create configured pulse counter entities."""
    devices = entry.options.get("devices", entry.data.get("devices", []))
    entities_by_device: dict[str, dict[int, SmartCloudAgePulseSensor]] = {}
    diagnostics_by_device: dict[
        str, tuple[SmartCloudAgeRSSISensor, SmartCloudAgeUptimeSensor, SmartCloudAgeHealthSensor]
    ] = {}
    schedules_by_device: dict[str, tuple[SmartCloudAgeScheduleSensor, SmartCloudAgeIrScheduleSensor]] = {}
    ir_names: dict[str, IrFrameNames] = {}
    entities = []

    for device in devices:
        device_id = device.get("device_id")
        alias = device.get("alias") or device_id
        if not device_id:
            continue
        channel_entities = entities_by_device.setdefault(device_id, {})
        rssi_entity = SmartCloudAgeRSSISensor(device_id, alias)
        uptime_entity = SmartCloudAgeUptimeSensor(device_id, alias)
        health_entity = SmartCloudAgeHealthSensor(device_id, alias)
        diagnostics_by_device[device_id] = (rssi_entity, uptime_entity, health_entity)
        entities.extend((rssi_entity, uptime_entity, health_entity))
        schedules_by_device[device_id] = (
            SmartCloudAgeScheduleSensor(device_id, alias), SmartCloudAgeIrScheduleSensor(device_id, alias)
        )
        entities.extend(schedules_by_device[device_id])
        ir_names[device_id] = IrFrameNames(hass, device_id, device.get("signature"))
        for meter in device.get("meters", []):
            channel = int(meter["channel"])
            entity = SmartCloudAgePulseSensor(device_id, alias, meter)
            channel_entities[channel] = entity
            entities.append(entity)

    demand = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("demand", {})
    entities.extend(build_demand_sensors(demand.values()))

    async_add_entities(entities)

    ## @brief Shows a schedule that fired and tells the automations and the logbook.
    def tell_schedule(device_id: str, fired: dict[str, Any]) -> None:
        last, last_ir = schedules_by_device[device_id]
        last.update_schedule(fired)
        if fired["type"] == schedule.TYPE_IR:
            last_ir.update_schedule(fired)
        hass.bus.async_fire(
            schedule.EVENT_SCHEDULE, {"device_id": device_id, "controller": last.alias, **fired}
        )

    ## @brief Tells an IR schedule once the name of its frame is known (or did not come).
    async def tell_infrared(device_id: str, fired: dict[str, Any]) -> None:
        received = hass.loop.time()
        name = await ir_names[device_id].async_get(fired["frame"])
        waited_ms = round((hass.loop.time() - received) * 1000)
        tell_schedule(device_id, {**fired, "name": name, "age_ms": fired["age_ms"] + waited_ms})

    firmware_seen: dict[str, str] = {}

    ## @brief Shows the firmware version from the message envelope on the controller device.
    #  @param device_id Controller identifier.
    #  @param data Decoded MQTT message.
    def update_firmware(device_id: str, data: dict[str, Any]) -> None:
        version = firmware_of(data)
        if version is None or firmware_seen.get(device_id) == version:
            return
        registry = dr.async_get(hass)
        device = registry.async_get_device(identifiers={(DOMAIN, device_id)})
        if device is None:
            return
        firmware_seen[device_id] = version
        if device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)

    ## @brief Processes telemetry received from a configured MQTT controller.
    #  @param msg MQTT message containing JSON telemetry.
    async def message_received(msg):
        try:
            raw = msg.payload.decode("utf-8") if isinstance(msg.payload, bytes) else msg.payload
            if is_ir_response(raw) or is_scenario_response(raw) or dp.is_demand_response(raw):
                return
            data = json.loads(raw)

            device_id = data.get("device") or msg.topic.split("/")[1]
            configured = entities_by_device.get(device_id)
            # A controller without meters still has RSSI and uptime.
            if configured is None:
                return

            update_firmware(device_id, data)
            fired = schedule.from_message(data)
            if fired is not None:
                if fired["type"] == schedule.TYPE_IR:
                    entry.async_create_background_task(
                        hass, tell_infrared(device_id, fired), "smartcloudage ir schedule"
                    )
                else:
                    tell_schedule(device_id, fired)
            ir_names[device_id].learn(schedule.frame_answer(data))
            # Dimmer and scene inputs (2.0.22a+): every gesture, for automations.
            gesture = input_event.from_message(data)
            if gesture is not None:
                hass.bus.async_fire(
                    input_event.EVENT_INPUT,
                    {"device_id": device_id, "controller": schedules_by_device[device_id][0].alias, **gesture},
                )

            rssi_entity, uptime_entity, health_entity = diagnostics_by_device[device_id]
            rssi = _first_numeric(data, ("Wifi_db", "wifi_db", "RSSI", "rssi"))
            if rssi is not None:
                rssi_entity.update_rssi(round(rssi))

            uptime = _first_numeric(data, ("uptime", "Uptime", "UPTIME"))
            if uptime is not None and uptime >= 0:
                uptime_entity.update_uptime(round(uptime))

            # CBIT (2.0.18b+): summary in every envelope, detail in the CBIT message.
            detail = cbit.from_message(data)
            if detail is not None:
                health_entity.update_detail(detail)
                hass.bus.async_fire(
                    cbit.EVENT_CBIT,
                    {"device_id": device_id, "controller": health_entity.alias, "state": cbit.state_of(detail["status"]),
                     "faults": detail["faults"], "cfg_inputs": detail["cfg_inputs"],
                     "cfg_servers": detail["cfg_servers"]},
                )
            else:
                summary = cbit.from_envelope(data)
                if summary is not None:
                    health_entity.update_summary(*summary)
            pbit = cbit.from_pbit(data)
            if pbit is not None:
                health_entity.update_pbit(pbit)

            if str(data.get("message", "")).upper() != "PULSE_SENSOR":
                return

            for pulse in data.get("Pulses", []):
                channel = int(pulse.get("Sensor", 0))
                entity = configured.get(channel)
                if entity is None:
                    continue
                entity.update_pulses(decode_pulse_count(pulse.get("lsb", 0), pulse.get("msb", 0)))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as err:
            _LOGGER.warning("Invalid SmartCloudAge pulse payload on %s: %s", msg.topic, err)

    for device_id in entities_by_device:
        unsubscribe = await mqtt.async_subscribe(
            hass,
            f"CloudAge/{device_id}/OutTopic/#",
            message_received,
            0,
        )
        entry.async_on_unload(unsubscribe)


## @brief Firmware version in the envelope of spontaneous messages ("firmware": "2.0.18").
#  @param data Decoded MQTT message.
#  @return The version, or None when the message does not carry one.
def firmware_of(data: dict[str, Any]) -> str | None:
    """Return the firmware version carried by a controller message, if any."""
    version = data.get("firmware")
    if not isinstance(version, str):
        return None
    version = version.strip()
    return version or None


## @brief Base class for controller diagnostic sensors.
class SmartCloudAgeDiagnosticSensor(SensorEntity):
    """Base diagnostic entity linked to a SmartCloudAge controller."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, device_id: str, alias: str) -> None:
        ## @brief Initializes the controller identity and empty sensor state.
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        self._device_id = device_id
        self._alias = alias
        self._attr_native_value = None

    @property
    def device_info(self):
        """Link the diagnostic sensor to its controller."""
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": f"SmartCloudAge {self._alias}",
            "manufacturer": "SmartCloudAge",
            "model": "MQTT Controller",
        }


## @brief Reports Wi-Fi strength and transition-based signal alarms.
class SmartCloudAgeRSSISensor(SmartCloudAgeDiagnosticSensor):
    """Wi-Fi signal strength with transition-based alarms."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = "dBm"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, device_id: str, alias: str) -> None:
        ## @brief Initializes a controller Wi-Fi signal sensor.
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        super().__init__(device_id, alias)
        self._attr_name = f"{alias} Sinal Wi-Fi"
        self._attr_unique_id = f"smartcloudage_{device_id}_wifi_rssi"
        self._quality = None

    @property
    def extra_state_attributes(self):
        """Expose the quality and alarm thresholds."""
        return {
            "signal_quality": self._quality,
            "alarm": self._quality in {"poor", "critical"},
            "warning_threshold_dbm": RSSI_WARNING_DBM,
            "critical_threshold_dbm": RSSI_CRITICAL_DBM,
        }

    ## @brief Updates RSSI state and logs signal-quality transitions.
    #  @param rssi New received signal strength in dBm.
    def update_rssi(self, rssi: int) -> None:
        """Update RSSI and log only signal quality transitions."""
        previous_quality = self._quality
        self._attr_native_value = rssi
        self._quality = classify_rssi(rssi)

        if self._quality != previous_quality:
            if self._quality == "critical":
                _LOGGER.error(
                    "SmartCloudAge %s Wi-Fi signal is critical: %d dBm",
                    self._alias,
                    rssi,
                )
            elif self._quality == "poor":
                _LOGGER.warning(
                    "SmartCloudAge %s Wi-Fi signal is poor: %d dBm",
                    self._alias,
                    rssi,
                )
            elif previous_quality in {"poor", "critical"}:
                _LOGGER.info(
                    "SmartCloudAge %s Wi-Fi signal recovered: %d dBm (%s)",
                    self._alias,
                    rssi,
                    self._quality,
                )

        self.async_write_ha_state()


## @brief Reports controller uptime and detects counter regressions.
class SmartCloudAgeUptimeSensor(SmartCloudAgeDiagnosticSensor):
    """Controller uptime with reboot detection."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_unit_of_measurement = UnitOfTime.HOURS

    def __init__(self, device_id: str, alias: str) -> None:
        ## @brief Initializes a controller uptime sensor.
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        super().__init__(device_id, alias)
        self._attr_name = f"{alias} Uptime"
        self._attr_unique_id = f"smartcloudage_{device_id}_uptime"

    ## @brief Updates uptime and reports a probable controller restart.
    #  @param uptime New controller uptime in seconds.
    def update_uptime(self, uptime: int) -> None:
        """Update uptime and report a controller restart."""
        previous_uptime = self._attr_native_value
        if previous_uptime is not None and uptime < previous_uptime:
            _LOGGER.warning(
                "SmartCloudAge %s restarted: uptime dropped from %d to %d seconds",
                self._alias,
                previous_uptime,
                uptime,
            )
        self._attr_native_value = uptime
        self.async_write_ha_state()


## @brief Controller self-test (CBIT, firmware 2.0.18b+): ok, warning or failure.
class SmartCloudAgeHealthSensor(SmartCloudAgeDiagnosticSensor):
    """Controller health from its continuous built-in test (CBIT)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(cbit.STATES)
    _attr_translation_key = "cbit"

    def __init__(self, device_id: str, alias: str) -> None:
        ## @brief Initializes a controller health sensor (unknown until the first report).
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        super().__init__(device_id, alias)
        self._attr_name = f"{alias} Saúde"
        self._attr_unique_id = f"smartcloudage_{device_id}_cbit"
        self._mask: int | None = None
        self._detail: dict[str, Any] | None = None
        self._pbit: dict[str, Any] | None = None

    @property
    def alias(self) -> str:
        """Controller name, for events."""
        return self._alias

    @property
    def extra_state_attributes(self):
        """Faults by name and the last CBIT detail."""
        attrs: dict[str, Any] = {
            "faults": cbit.names_of(self._mask) if self._mask is not None else [],
            "fault_mask": self._mask,
            "problem": self._attr_native_value not in (None, "ok"),
        }
        if self._detail is not None:
            attrs.update({k: v for k, v in self._detail.items() if k not in ("status", "mask", "faults")})
        if self._pbit is not None:
            attrs.update(self._pbit)
        return attrs

    ## @brief Applies a PBIT message (power-on self-test result).
    #  @param detail Output of cbit.from_pbit().
    def update_pbit(self, detail: dict[str, Any]) -> None:
        """Keep the boot self-test result as attributes."""
        if detail["pbit_state"] != "ok":
            _LOGGER.warning("SmartCloudAge %s PBIT %s: %s", self._alias, detail["pbit_state"],
                            ", ".join(detail["pbit_faults"]) or "-")
        self._pbit = detail
        self.async_write_ha_state()

    ## @brief Applies the summary of a message envelope.
    #  @param status 0 OK, 1 warning, 2 failure.
    #  @param mask Fault bitmask.
    def update_summary(self, status: int, mask: int) -> None:
        """Update from the "cbit" envelope field; writes only on change."""
        state = cbit.state_of(status)
        if state == self._attr_native_value and mask == self._mask:
            return
        self._log_transition(state, mask)
        self._attr_native_value = state
        self._mask = mask
        self.async_write_ha_state()

    ## @brief Applies a CBIT message.
    #  @param detail Output of cbit.from_message().
    def update_detail(self, detail: dict[str, Any]) -> None:
        """Update from the CBIT message (always writes: the detail may change)."""
        state = cbit.state_of(detail["status"])
        self._log_transition(state, detail["mask"])
        self._attr_native_value = state
        self._mask = detail["mask"]
        self._detail = detail
        self.async_write_ha_state()

    ## @brief Logs a health change of the controller.
    #  @param state New state.
    #  @param mask New fault mask.
    def _log_transition(self, state: str, mask: int) -> None:
        if state == self._attr_native_value and mask == self._mask:
            return
        faults = ", ".join(cbit.names_of(mask)) or "-"
        if state == "failure":
            _LOGGER.error("SmartCloudAge %s CBIT failure: %s", self._alias, faults)
        elif state == "warning":
            _LOGGER.warning("SmartCloudAge %s CBIT warning: %s", self._alias, faults)
        elif self._attr_native_value not in (None, "ok"):
            _LOGGER.info("SmartCloudAge %s CBIT back to OK", self._alias)


## @brief Exposes an accumulated pulse counter as a native HA sensor.
class SmartCloudAgePulseSensor(SensorEntity):
    """Accumulated pulse meter exposed as a native HA sensor."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 3
    _attr_should_poll = False

    def __init__(self, device_id: str, alias: str, meter: dict[str, Any]) -> None:
        ## @brief Initializes conversion and identity settings for a pulse meter.
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        #  @param meter Pulse channel, factor, offset, type, unit and name settings.
        self._device_id = device_id
        self._channel = int(meter["channel"])
        self._factor = float(meter.get("factor", 1.0))
        self._offset = float(meter.get("offset", 0.0))
        meter_type = meter.get("type")
        self._attr_name = meter.get("name") or f"{alias} Sensor {self._channel}"
        self._attr_unique_id = f"smartcloudage_{device_id}_pulse_{self._channel}"
        self._attr_native_unit_of_measurement = NATIVE_UNITS.get(
            meter_type, meter.get("unit") or "pulses"
        )
        self._attr_device_class = DEVICE_CLASSES.get(meter_type)
        self._attr_native_value = None
        self._raw_pulses = None
        self._alias = alias

    @property
    def extra_state_attributes(self):
        """Expose the raw counter and conversion settings."""
        return {
            "raw_pulses": self._raw_pulses,
            "pulse_factor": self._factor,
            "offset": self._offset,
            "channel": self._channel,
        }

    @property
    def device_info(self):
        """Link the sensor to its SmartCloudAge controller."""
        return {
            "identifiers": {(DOMAIN, self._device_id)},
            "name": f"SmartCloudAge {self._alias}",
            "manufacturer": "SmartCloudAge",
            "model": "MQTT Controller",
        }

    ## @brief Converts and publishes a new accumulated pulse count.
    #  @param raw_pulses Unsigned accumulated pulse value received from firmware.
    def update_pulses(self, raw_pulses: int) -> None:
        """Apply the configured conversion factor and update HA."""
        self._raw_pulses = raw_pulses
        self._attr_native_value = round(
            raw_pulses * self._factor + self._offset, 9
        )
        self.async_write_ha_state()



## @brief Last schedule that fired on the controller, for outputs or infrared.
class SmartCloudAgeScheduleSensor(SmartCloudAgeDiagnosticSensor, RestoreEntity):
    """When the last schedule fired (state) and what it did (attributes)."""

    _LABEL = "Último agendamento"
    _KEY = "last_schedule"

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:calendar-clock"

    ## Attributes kept across restarts of Home Assistant.
    _FIELDS = ("type", "schedule", "name", "action", "outputs", "frame", "schedule_time", "ok")

    def __init__(self, device_id: str, alias: str) -> None:
        ## @brief Initializes the sensor (unknown until a schedule fires).
        #  @param device_id Unique controller identifier.
        #  @param alias Human-readable controller name.
        super().__init__(device_id, alias)
        self._attr_name = f"{alias} {self._LABEL}"
        self._attr_unique_id = f"smartcloudage_{device_id}_{self._KEY}"
        self._fired: dict[str, Any] = {}

    @property
    def alias(self) -> str:
        """Controller name, for events."""
        return self._alias

    @property
    def extra_state_attributes(self):
        """What the schedule did; a description ready for cards and notifications."""
        if not self._fired:
            return None
        attrs = {key: self._fired[key] for key in self._FIELDS if key in self._fired}
        attrs["description"] = schedule.describe(self._fired, self.hass.config.language if self.hass else None)
        return attrs

    async def async_added_to_hass(self) -> None:
        """Restore the last schedule: the controller only tells it once."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        when: datetime | None = dt_util.parse_datetime(last.state) if last is not None else None
        if when is None or self._fired or "type" not in last.attributes:
            return
        self._attr_native_value = when
        self._fired = {key: last.attributes[key] for key in self._FIELDS if key in last.attributes}

    ## @brief Applies a schedule that fired.
    #  @param fired Output of schedule.from_message().
    def update_schedule(self, fired: dict[str, Any]) -> None:
        """Show the schedule; a message that waited for the broker keeps its real time."""
        when = dt_util.utcnow() - timedelta(milliseconds=fired["age_ms"])
        # One that waited (for the broker or for the frame name) does not hide a later one.
        if self._fired and self._attr_native_value is not None and when < self._attr_native_value <= dt_util.utcnow():
            return
        self._attr_native_value = when
        self._fired = fired
        self.async_write_ha_state()


## @brief Last infrared schedule of a controller, not replaced by the output schedules.
class SmartCloudAgeIrScheduleSensor(SmartCloudAgeScheduleSensor):
    """When the last IR schedule fired and which command it sent."""

    _attr_icon = "mdi:remote"
    _LABEL = "Último agendamento IR"
    _KEY = "last_ir_schedule"


## @brief Names of the IR frames stored on a controller.
class IrFrameNames:
    """Asks the controller for the name of a frame; remembers it for when it does not answer."""

    def __init__(self, hass, device_id: str, signature: str | None = None) -> None:
        self.hass = hass
        self._device_id = device_id
        self._signature = signature or device_id
        self._names: dict[int, str | None] = {}
        self._lock = asyncio.Lock()  # one question at a time: "not found" does not say which frame
        self._waiting: tuple[int, asyncio.Future] | None = None

    ## @brief Takes the answer of the controller, asked here or by the SCA Command.
    #  @param answer Output of schedule.frame_answer().
    def learn(self, answer: tuple[int | None, str | None] | None) -> None:
        if answer is None:
            return
        frame, name = answer
        if frame is not None:
            self._names[frame] = name
        if self._waiting is not None and frame in (None, self._waiting[0]) and not self._waiting[1].done():
            self._waiting[1].set_result(None)

    ## @brief Name of a frame, asked again every time: it may have been changed in the SCA Command.
    #  @return The name, the last known one when the controller does not answer, or None.
    async def async_get(self, frame: int) -> str | None:
        async with self._lock:
            waiting = self.hass.loop.create_future()
            self._waiting = (frame, waiting)
            try:
                await mqtt.async_publish(
                    self.hass,
                    f"CloudAge/{self._device_id}",
                    json.dumps(schedule.frame_request(self._signature, frame)),
                    0,
                    False,
                )
                await asyncio.wait_for(waiting, IR_NAME_TIMEOUT_S)
            except (HomeAssistantError, TimeoutError) as err:
                _LOGGER.debug("SmartCloudAge %s: no name for IR frame %s (%s)", self._device_id, frame, err)
            finally:
                self._waiting = None
            return self._names.get(frame)


# ---------------------------------------------------------------------------------------------- demand controller

## @brief Sensors of the demand controllers: one set per controller and two per load.
def build_demand_sensors(controllers) -> list:
    entities = []
    for controller in controllers:
        entities.extend((
            DemandPowerSensor(controller, "power", "power_w"),
            DemandPowerSensor(controller, "projected", "proj_w"),
            DemandPowerSensor(controller, "limit", "limit_w"),
            DemandPeriodSensor(controller),
            DemandShedSensor(controller),
        ))
        for index, load in enumerate(controller.loads()):
            entities.append(DemandLoadPowerSensor(controller, index, load))
            entities.append(DemandLoadStateSensor(controller, index, load))
    return entities


class DemandPowerSensor(DemandEntity, SensorEntity):
    """Power now, projected demand of the window or limit in use (W)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_display_precision = 1

    def __init__(self, controller, key: str, field: str) -> None:
        self._init_demand(controller, key)
        self._field = field
        self._attr_translation_key = f"demand_{key}"

    @property
    def native_value(self):
        value = (self.controller.state or {}).get(self._field)
        return float(value) if isinstance(value, (int, float)) else None

    @property
    def extra_state_attributes(self) -> dict:
        state = self.controller.state or {}
        if self._field == "proj_w":
            limit = float(state.get("limit_w") or 0)
            projected = float(state.get("proj_w") or 0)
            return {
                "percent_of_limit": round(projected / limit * 100, 1) if limit > 0 else None,
                "window_energy_wh": state.get("energy_wh"),
                "window_elapsed_s": state.get("elapsed_s"),
                "window_s": state.get("window_s"),
            }
        if self._field == "limit_w":
            return {"contract_w": state.get("contract_w"), "time_valid": bool(state.get("time_valid", 1)),
                    "holiday": bool(state.get("holiday", 0)), "mode": state.get("mode")}
        return {}


class DemandPeriodSensor(DemandEntity, SensorEntity):
    """Tariff period in use: peak, off-peak, safe (no valid time) or legacy (fixed limit)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(dp.PERIODS)
    _attr_translation_key = "demand_period"

    def __init__(self, controller) -> None:
        self._init_demand(controller, "period")

    @property
    def native_value(self):
        period = (self.controller.state or {}).get("period")
        return period if period in dp.PERIODS else None


class DemandShedSensor(DemandEntity, SensorEntity):
    """How many loads the controller has switched off; their names as an attribute."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_translation_key = "demand_shed"

    def __init__(self, controller) -> None:
        self._init_demand(controller, "shed")

    @property
    def native_value(self):
        return dp.shed_count(self.controller.state)

    @property
    def extra_state_attributes(self) -> dict:
        state = self.controller.state or {}
        return {
            "loads": [dp.load_label(load) for load in self.controller.loads()
                      if dp.load_state(state, load, self.controller.outputs) in (dp.LOAD_SHED, dp.LOAD_EXCESS)],
            "excess_loads": [dp.load_label(load) for load in self.controller.loads()
                             if dp.load_state(state, load, self.controller.outputs) == dp.LOAD_EXCESS],
            "fault": bool(state.get("fault", 0)),
            "events": state.get("events"),
        }


class DemandLoadPowerSensor(DemandEntity, SensorEntity):
    """Measured power of one load (W), from its own pulse meter."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_suggested_display_precision = 1

    def __init__(self, controller, index: int, load: dict) -> None:
        self._index = index
        self._out = int(load["out"])
        self._init_demand(controller, f"out{self._out}_power")
        self._attr_name = f"{dp.load_label(load)} potência"

    @property
    def available(self) -> bool:
        return super().available and dp.measured_w(self.controller.state, self._index) is not None

    @property
    def native_value(self):
        return dp.measured_w(self.controller.state, self._index)

    @property
    def extra_state_attributes(self) -> dict:
        load = next((item for item in self.controller.loads() if int(item["out"]) == self._out), {})
        return {"output": self._out, "meter_input": load.get("in"), "registered_power_w": load.get("power_w"),
                "priority": load.get("priority"), "tolerance_pct": int(load.get("over_pct", 0))}


class DemandLoadStateSensor(DemandEntity, SensorEntity):
    """State of one load: on, off, shed, off for excess, switched on by hand, waiting to start or protected."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(dp.LOAD_STATES)
    _attr_translation_key = "demand_load_state"

    def __init__(self, controller, index: int, load: dict) -> None:
        self._out = int(load["out"])
        self._init_demand(controller, f"out{self._out}_state")
        self._attr_name = f"{dp.load_label(load)} estado"

    @property
    def native_value(self):
        load = next((item for item in self.controller.loads() if int(item["out"]) == self._out), None)
        if load is None:
            return None
        return dp.load_state(self.controller.state, load, self.controller.outputs)

    @property
    def extra_state_attributes(self) -> dict:
        return {"output": self._out}
