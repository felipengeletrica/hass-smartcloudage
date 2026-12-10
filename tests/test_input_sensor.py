"""Alarm and contact sensors on the inputs: INPUT_STATUS parsing, NC/NO logic, scenarios and options flow."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartcloudage.binary_sensor import SmartCloudAgeInputSensor
from custom_components.smartcloudage.config_flow import DOMAIN
from custom_components.smartcloudage.input_sensor import (
    CONTACT_NC,
    CONTACT_NO,
    SCENARIO_MONITOR,
    SCENARIO_PRESENCE_OUTPUT,
    InputSensor,
    async_write_sensor_scenario,
    build_input_sensors,
    inputs_from_message,
    sensor_active,
    sensor_scenario,
)

SENSOR = {"id": "s1a2", "name": "Alarme corredor", "input": 12, "contact": "nc", "device_class": "motion", "count": 3}


def _status(mask, as_text=False):
    inner = {"message": "INPUT_STATUS", "Input": {"Inputs": mask}}
    return json.dumps({"device": "controller-01", "message": json.dumps(inner) if as_text else inner})


# ---------------------------------------------------------------------------
# INPUT_STATUS and contact logic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("as_text", [False, True])
def test_inputs_from_message_object_or_text(as_text):
    assert inputs_from_message(_status(2048, as_text)) == 2048


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps({"message": "KeepAlive", "Output": {"Outputs": 5}}),
        json.dumps({"message": {"message": "OUTPUT_STATUS", "Output": {"Outputs": 1}}}),
        json.dumps({"message": {"message": "INPUT_STATUS"}}),
        "not json",
        "[]",
    ],
)
def test_inputs_from_message_ignores_other_messages(raw):
    assert inputs_from_message(raw) is None


def test_nc_sensor_is_on_when_the_loop_opens():
    rest = 1 << 11  # IN 12 closed: every NC sensor of the loop at rest
    assert sensor_active(rest, 12, CONTACT_NC) is False
    assert sensor_active(0, 12, CONTACT_NC) is True  # motion, broken wire or sensor without power


def test_no_sensor_is_on_when_the_contact_closes():
    assert sensor_active(1 << 2, 3, CONTACT_NO) is True
    assert sensor_active(0, 3, CONTACT_NO) is False


def test_build_sensors_skips_invalid(hass):
    devices = [{"device_id": "controller-01", "input_sensors": [SENSOR, {"id": "x", "name": "Ruim", "input": 17}]}]
    (sensor,) = build_input_sensors(hass, devices)
    assert sensor.input == 12 and sensor.contact == CONTACT_NC and sensor.sensors_in_series == 3
    assert sensor.unique_id == "smartcloudage_controller-01_input_s1a2"


# ---------------------------------------------------------------------------
# Scenario written to the controller
# ---------------------------------------------------------------------------


def test_presence_scenario_inverts_nc_contacts():
    scenario = sensor_scenario(12, CONTACT_NC, SCENARIO_PRESENCE_OUTPUT, output=12, time_s=30)
    assert scenario == {"index": 12, "output": 1 << 11, "type": 3, "time_ms": 30000, "debounce": 100, "invert": 1}
    assert sensor_scenario(5, CONTACT_NO, SCENARIO_PRESENCE_OUTPUT, output=1)["invert"] == 0


def test_monitor_scenario_is_not_used_and_keeps_debounce():
    scenario = sensor_scenario(12, CONTACT_NC, SCENARIO_MONITOR, previous={"debounce": 500, "type": 5})
    assert scenario["type"] == 0 and scenario["output"] == 0 and scenario["debounce"] == 500


def test_presence_scenario_needs_an_output():
    with pytest.raises(ValueError):
        sensor_scenario(12, CONTACT_NC, SCENARIO_PRESENCE_OUTPUT, output=None)


async def test_write_sensor_scenario_reads_back():
    client = SimpleNamespace(
        async_read=AsyncMock(side_effect=[(True, {"type": 0}), (True, {"type": 3})]),
        async_write=AsyncMock(return_value=True),
    )
    assert await async_write_sensor_scenario(client, 12, CONTACT_NC, SCENARIO_PRESENCE_OUTPUT, 12, 30) is None
    written = client.async_write.call_args.args[0]
    assert written["type"] == 3 and written["invert"] == 1


@pytest.mark.parametrize(
    ("reads", "written", "error"),
    [
        ([(False, None)], True, "controller_no_response"),
        ([(True, {})], False, "sensor_write_failed"),
        ([(True, {}), (True, {"type": 0})], True, "sensor_write_failed"),
    ],
)
async def test_write_sensor_scenario_errors(reads, written, error):
    client = SimpleNamespace(async_read=AsyncMock(side_effect=reads), async_write=AsyncMock(return_value=written))
    assert await async_write_sensor_scenario(client, 12, CONTACT_NC, SCENARIO_PRESENCE_OUTPUT, 12) == error


# ---------------------------------------------------------------------------
# Binary sensor entity
# ---------------------------------------------------------------------------


async def test_entity_follows_input_status(hass):
    entity = SmartCloudAgeInputSensor(InputSensor(hass, "controller-01", "Bancada", SENSOR))
    assert entity.is_on is None  # unknown until the first INPUT_STATUS
    assert entity.device_class == "motion"
    msg = SimpleNamespace(payload=_status(1 << 11).encode())
    await entity._message_received(msg)
    assert entity.is_on is False and entity.extra_state_attributes["contact_closed"] is True
    await entity._message_received(SimpleNamespace(payload=_status(0).encode()))
    assert entity.is_on is True
    assert entity.extra_state_attributes["contact"] == "NF"
    assert entity.extra_state_attributes["sensors_in_series"] == 3


async def test_entity_ignores_other_messages(hass):
    entity = SmartCloudAgeInputSensor(InputSensor(hass, "controller-01", "Bancada", SENSOR))
    await entity._message_received(SimpleNamespace(payload=json.dumps({"message": "KeepAlive"}).encode()))
    assert entity.is_on is None


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------


def _entry(hass, sensors=None, windows=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": [
                {
                    "device_id": "controller-01",
                    "outputs": 16,
                    "alias": "Bancada",
                    "meters": [],
                    "air_conditioners": [],
                    "tv_remotes": [],
                    "windows": windows or [],
                    "input_sensors": sensors or [],
                }
            ]
        },
    )
    entry.add_to_hass(hass)
    return entry


FORM = {
    "name": "Alarme corredor",
    "input": "12",
    "contact": "nc",
    "device_class": "motion",
    "count": 3,
    "scenario": "keep",
    "output": 12,
    "time": 30,
}


async def _open(hass, entry, step="add_sensor"):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert {"add_sensor", "edit_sensor", "delete_sensor"} <= set(result["menu_options"])
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})


async def test_add_sensor_keeps_the_scenario(hass):
    entry = _entry(hass)
    result = await _open(hass, entry)
    assert result["step_id"] == "sensor"
    with patch(
        "custom_components.smartcloudage.config_flow.async_write_sensor_scenario", new_callable=AsyncMock
    ) as write:
        result = await hass.config_entries.options.async_configure(result["flow_id"], FORM)
    write.assert_not_called()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (sensor,) = result["data"]["devices"][0]["input_sensors"]
    assert sensor["input"] == 12 and sensor["contact"] == "nc" and sensor["count"] == 3
    assert "output" not in sensor and len(sensor["id"]) == 8


async def test_add_sensor_writes_the_presence_scenario(hass):
    entry = _entry(hass)
    result = await _open(hass, entry)
    with patch(
        "custom_components.smartcloudage.config_flow.async_write_sensor_scenario",
        new_callable=AsyncMock,
        return_value=None,
    ) as write:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**FORM, "scenario": "presence"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert write.call_args.args[1:] == (12, "nc", "presence", 12, 30.0)
    (sensor,) = result["data"]["devices"][0]["input_sensors"]
    assert sensor["output"] == 12 and sensor["time"] == 30.0


async def test_add_sensor_write_error(hass):
    entry = _entry(hass)
    result = await _open(hass, entry)
    with patch(
        "custom_components.smartcloudage.config_flow.async_write_sensor_scenario",
        new_callable=AsyncMock,
        return_value="controller_no_response",
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**FORM, "scenario": "monitor"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "controller_no_response"}


async def test_sensor_input_validation(hass):
    window = {"id": "w1", "name": "Janela", "open_input": 1, "open_mask": 1, "close_mask": 2}
    entry = _entry(hass, sensors=[SENSOR], windows=[window])
    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**FORM, "input": "2"})
    assert result["errors"] == {"input": "sensor_input_window"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**FORM, "input": "12"})
    assert result["errors"] == {"input": "sensor_input_in_use"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**FORM, "name": " ", "input": "5"})
    assert result["errors"] == {"name": "name_required"}


async def test_edit_and_delete_sensor(hass):
    entry = _entry(hass, sensors=[SENSOR])
    result = await _open(hass, entry, "edit_sensor")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"sensor": 0})
    assert result["step_id"] == "sensor"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**FORM, "name": "Sala"})
    (sensor,) = result["data"]["devices"][0]["input_sensors"]
    assert sensor["id"] == SENSOR["id"] and sensor["name"] == "Sala"

    result = await _open(hass, entry, "delete_sensor")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"sensor": 0})
    assert result["step_id"] == "confirm_delete_sensor"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"confirm": True})
    assert result["data"]["devices"][0]["input_sensors"] == []


async def test_no_sensors_aborts_edit(hass):
    entry = _entry(hass)
    result = await _open(hass, entry, "edit_sensor")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_sensors_configured"
