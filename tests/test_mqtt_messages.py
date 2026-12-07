"""MQTT message handling of the sensor and switch platforms."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.smartcloudage import sensor, switch

DEVICE = "controller-01"
# Firmware 2.0.5 reply to command 32 READ: the status object is not escaped.
IR_STATUS = (
    '{"product":1,"protocol":"0.4.3","serial":"47","device":"controller-01","response":{"type":3,'
    '"command":32,"status":"{"initialized":1,"busy":0,"last_segments":4,"tx_counter":2}"},'
    '"signature":"controller-01"}'
)
KEEPALIVE = json.dumps(
    {"product": 1, "firmware": "2.0.5", "device": DEVICE, "Wifi_db": "-49", "message": "KeepAlive", "uptime": 61}
)


async def _setup(module, hass):
    entry = Mock(entry_id="e1", options={}, data={"devices": [{"device_id": DEVICE, "outputs": 2, "meters": []}]})
    added = []
    with patch.object(module.mqtt, "async_subscribe", new_callable=AsyncMock, return_value=Mock()) as sub:
        await module.async_setup_entry(hass, entry, added.extend)
    for entity in added:
        entity.hass = hass
        entity.async_write_ha_state = Mock()
    return added, sub.call_args.args[2]


def _msg(payload):
    return SimpleNamespace(topic=f"CloudAge/{DEVICE}/OutTopic/", payload=payload.encode())


async def test_controller_without_meters_reports_rssi_and_uptime(hass):
    entities, callback = await _setup(sensor, hass)

    await callback(_msg(KEEPALIVE))

    values = {type(e).__name__: e.native_value for e in entities}
    assert values["SmartCloudAgeRSSISensor"] == -49
    assert values["SmartCloudAgeUptimeSensor"] == 61


async def test_ir_status_reply_is_not_logged_as_invalid(hass, caplog):
    _, sensor_callback = await _setup(sensor, hass)
    _, switch_callback = await _setup(switch, hass)

    with caplog.at_level(logging.WARNING):
        await sensor_callback(_msg(IR_STATUS))
        await switch_callback(_msg(IR_STATUS))

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_pulse_count_uses_32_bit_halves():
    assert sensor.decode_pulse_count(70321, 0) == 70321
    assert sensor.decode_pulse_count("65536", "0") == 65536
    assert sensor.decode_pulse_count(5, 1) == (1 << 32) + 5


async def test_pulse_counter_above_16_bits_is_not_truncated(hass):
    entry = Mock(
        entry_id="e1",
        options={},
        data={"devices": [{"device_id": DEVICE, "outputs": 2, "meters": [{"channel": 1, "type": "water"}]}]},
    )
    added = []
    with patch.object(sensor.mqtt, "async_subscribe", new_callable=AsyncMock, return_value=Mock()) as sub:
        await sensor.async_setup_entry(hass, entry, added.extend)
    for entity in added:
        entity.hass = hass
        entity.async_write_ha_state = Mock()
    callback = sub.call_args.args[2]

    # Firmware 2.0.11a: lsb/msb are the low/high 32 bits of a 64-bit counter.
    pulses = {
        "product": 1, "protocol": "0.4.3", "firmware": "2.0.11a", "serial": "CA22610030425", "device": DEVICE,
        "message": "PULSE_SENSOR", "Pulses": [{"Sensor": 1, "lsb": 70321, "msb": 0}],
    }
    await callback(_msg(json.dumps(pulses)))

    meter = next(e for e in added if isinstance(e, sensor.SmartCloudAgePulseSensor))
    assert meter.extra_state_attributes["raw_pulses"] == 70321


# -- CBIT (firmware 2.0.18b+) --------------------------------------------------
def _health(entities):
    return next(e for e in entities if isinstance(e, sensor.SmartCloudAgeHealthSensor))


async def test_cbit_unknown_until_reported(hass):
    entities, callback = await _setup(sensor, hass)

    await callback(_msg(KEEPALIVE))  # firmware without CBIT

    assert _health(entities).native_value is None


async def test_cbit_summary_from_keepalive_envelope(hass):
    entities, callback = await _setup(sensor, hass)
    data = json.loads(KEEPALIVE)
    data["cbit"] = {"st": 1, "f": 1 << 6}

    await callback(_msg(json.dumps(data)))

    health = _health(entities)
    assert health.native_value == "warning"
    assert health.extra_state_attributes["faults"] == ["demand"]
    assert health.extra_state_attributes["problem"] is True


async def test_cbit_message_detail_and_event(hass):
    entities, callback = await _setup(sensor, hass)
    events = []
    hass.bus.async_listen("smartcloudage_cbit", events.append)
    cbit_msg = {
        "message": "CBIT", "st": 1, "f": (1 << 0) | (1 << 8), "faults": ["cfg", "reset"],
        "cfg_in": 1 << 15, "cfg_srv": 0, "heap": 90000, "in_scan": 0, "in_slow": 0, "ota": 0,
        "rst": "TASK_WDT", "boots": 12, "panics": 0, "wdts": 1, "brownouts": 0, "changes": 1,
    }
    payload = {"product": 1, "device": DEVICE, "cbit": {"st": 1, "f": 257}, "message": cbit_msg}

    await callback(_msg(json.dumps(payload)))
    await hass.async_block_till_done()

    health = _health(entities)
    attrs = health.extra_state_attributes
    assert health.native_value == "warning"
    assert attrs["faults"] == ["cfg", "reset"]
    assert attrs["cfg_inputs"] == 1 << 15
    assert attrs["reset_reason"] == "TASK_WDT"
    assert attrs["watchdogs"] == 1
    assert len(events) == 1
    assert events[0].data["faults"] == ["cfg", "reset"]
    assert events[0].data["state"] == "warning"


async def test_cbit_back_to_ok(hass):
    entities, callback = await _setup(sensor, hass)
    data = json.loads(KEEPALIVE)
    data["cbit"] = {"st": 2, "f": 1 << 1}
    await callback(_msg(json.dumps(data)))
    assert _health(entities).native_value == "failure"

    data["cbit"] = {"st": 0, "f": 0}
    await callback(_msg(json.dumps(data)))

    health = _health(entities)
    assert health.native_value == "ok"
    assert health.extra_state_attributes["faults"] == []
    assert health.extra_state_attributes["problem"] is False


async def test_pbit_message_sets_health_attributes(hass):
    entities, callback = await _setup(sensor, hass)
    pbit_msg = {"message": "PBIT", "st": 1, "f": 1 << 5, "faults": ["oled"], "ms": 38,
                "app": "app0", "flash": 4194304, "enc": 0, "rst": "POWERON"}
    payload = {"product": 1, "device": DEVICE, "cbit": {"st": 1, "f": 1 << 9}, "message": pbit_msg}

    await callback(_msg(json.dumps(payload)))

    health = _health(entities)
    attrs = health.extra_state_attributes
    assert health.native_value == "warning"
    assert attrs["faults"] == ["pbit"]
    assert attrs["pbit_state"] == "warning"
    assert attrs["pbit_faults"] == ["oled"]
    assert attrs["app_partition"] == "app0"


async def test_keepalive_sets_firmware_version_on_controller(hass):
    from homeassistant.helpers import device_registry as dr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain="smartcloudage", entry_id="e1")
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    registry.async_get_or_create(config_entry_id="e1", identifiers={("smartcloudage", DEVICE)})
    _, callback = await _setup(sensor, hass)

    await callback(_msg(KEEPALIVE))
    assert registry.async_get_device(identifiers={("smartcloudage", DEVICE)}).sw_version == "2.0.5"

    await callback(_msg(KEEPALIVE.replace("2.0.5", "2.0.18")))
    assert registry.async_get_device(identifiers={("smartcloudage", DEVICE)}).sw_version == "2.0.18"


def test_firmware_of_ignores_missing_or_blank_version():
    assert sensor.firmware_of({"firmware": " 2.0.18 "}) == "2.0.18"
    assert sensor.firmware_of({"firmware": ""}) is None
    assert sensor.firmware_of({"firmware": 18}) is None
    assert sensor.firmware_of({}) is None
