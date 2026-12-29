"""Config flow for SmartCloudAge."""

from __future__ import annotations

import uuid

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector

from .air_conditioner import (
    IR_NO_RESPONSE,
    IR_NO_SEGMENTS,
    IR_OUTPUTS,
    IR_SEGMENTS,
    IR_UNSUPPORTED,
    IrSender,
    find_device,
    ir_output_gpio,
)
from .envelope import key_text_valid
from .hvac import PROTOCOLS, brand_name, get_protocol
from .input_sensor import (
    CONTACT_NC,
    CONTACTS as SENSOR_CONTACTS,
    DEFAULT_DEVICE_CLASS as SENSOR_DEFAULT_CLASS,
    DEFAULT_TIME_S as SENSOR_DEFAULT_TIME_S,
    DEVICE_CLASSES as SENSOR_CLASSES,
    MAX_TIME_S as SENSOR_MAX_TIME_S,
    MIN_TIME_S as SENSOR_MIN_TIME_S,
    SCENARIO_CHOICES as SENSOR_SCENARIOS,
    SCENARIO_KEEP,
    SCENARIO_PRESENCE_OUTPUT,
    async_write_sensor_scenario,
)
from .pwm import PWM_CACHE, PwmController
from .pwm_protocol import dimmer_channels as pwm_dimmer_channels, status_text as pwm_status_text
from .tv_codes import PRESETS as TV_PRESETS
from .tv_remote import DEFAULT_PRESET as TV_DEFAULT_PRESET, tv_preset
from .window import (
    DEFAULT_DEVICE_CLASS as WINDOW_DEFAULT_CLASS,
    DEFAULT_TRAVEL_S as WINDOW_DEFAULT_TRAVEL_S,
    DEVICE_CLASSES as WINDOW_CLASSES,
    MAX_TRAVEL_S as WINDOW_MAX_TRAVEL_S,
    MIN_TRAVEL_S as WINDOW_MIN_TRAVEL_S,
    NUMBER_INPUTS,
    NUMBER_OUTPUTS,
    WINDOW_BAD_OUTPUTS,
    WINDOW_NO_RESPONSE,
    WINDOW_NOT_CONFIGURED,
    WINDOW_OK,
    ScenarioClient,
    async_configure_window,
    async_probe_window,
    mask_outputs,
    output_mask,
)

DOMAIN = "smartcloudage"
## Form error for each firmware probe result that blocks the registration.
FIRMWARE_ERRORS = {
    IR_NO_SEGMENTS: "firmware_no_segments",
    IR_UNSUPPORTED: "firmware_no_ir",
    IR_NO_RESPONSE: "controller_no_response",
}
## Form error for each window probe result that blocks the registration.
WINDOW_ERRORS = {
    WINDOW_NOT_CONFIGURED: "window_not_configured",
    WINDOW_BAD_OUTPUTS: "window_bad_outputs",
    WINDOW_NO_RESPONSE: "controller_no_response",
}
## How the outputs of a window are found.
WINDOW_SOURCE_READ = "read"  # read the WINDOW scenarios already on the controller
WINDOW_SOURCE_WRITE = "write"  # write the WINDOW scenarios now
WINDOW_SOURCE_MANUAL = "manual"  # outputs typed in, controller not queried
METER_TYPES = {
    "water": "Água",
    "gas": "Gás",
    "energy": "Energia elétrica",
    "count": "Contador genérico",
}


## @brief Builds the validation schema for a SmartCloudAge controller.
#  @param defaults Optional initial form values.
#  @return Voluptuous schema for controller identification and output settings.
def device_schema(defaults=None):
    """Build the controller form."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required("device_id", default=defaults.get("device_id", "")): str,
            vol.Required(
                "outputs", default=defaults.get("outputs", 16)
            ): vol.In({10: "10", 16: "16"}),
            vol.Optional("alias", default=defaults.get("alias", "")): str,
            vol.Required("configure_meter", default=False): bool,
        }
    )


## @brief Builds the validation schema for an accumulated pulse meter.
#  @param defaults Optional initial meter values.
#  @param include_add_another Whether to include the repeated-entry control.
#  @return Voluptuous schema containing channel, conversion and unit settings.
def meter_schema(defaults=None, *, include_add_another=True):
    """Build a pulse meter form."""
    defaults = defaults or {}
    fields = {
        vol.Required("channel", default=defaults.get("channel", 1)): vol.All(
            int, vol.Range(min=1, max=16)
        ),
        vol.Required("name", default=defaults.get("name", "")): str,
        vol.Required(
            "type", default=defaults.get("type", "water")
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    selector.SelectOptionDict(value=value, label=label)
                    for value, label in METER_TYPES.items()
                ],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Required("factor", default=defaults.get("factor", 0.01)): vol.Coerce(
            float
        ),
        vol.Required("offset", default=defaults.get("offset", 0.0)): vol.Coerce(
            float
        ),
        vol.Required("unit", default=defaults.get("unit", "m³")): str,
    }
    if include_add_another:
        fields[vol.Required("add_another", default=False)] = bool
    return vol.Schema(fields)


## @brief Required field, pre-filled only when editing an existing value.
#  @param key Field name.
#  @param default Current value, or @c None for a new air conditioner.
#  @return Voluptuous marker.
def _required(key, default):
    """A new A/C must choose brand and IR channel explicitly."""
    return vol.Required(key) if default is None else vol.Required(key, default=default)


## @brief Builds the form for an IR-controlled air conditioner.
#  @param defaults Optional initial values of the air conditioner.
#  @return Voluptuous schema with name, brand, IR output and room sensor.
def ac_schema(defaults=None):
    """Build the air conditioner form."""
    defaults = defaults or {}
    sensor_key = (
        vol.Optional(
            "temperature_sensor",
            description={"suggested_value": defaults["temperature_sensor"]},
        )
        if defaults.get("temperature_sensor")
        else vol.Optional("temperature_sensor")
    )
    return vol.Schema(
        {
            vol.Required("name", default=defaults.get("name", "")): str,
            _required("brand", defaults.get("brand")): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=brand.value, label=brand_name(brand))
                        for brand in PROTOCOLS
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            _required(
                "ir_output",
                str(ir_output_gpio(defaults["ir_output"])) if "ir_output" in defaults else None,
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=str(gpio), label=label)
                        for gpio, label in IR_OUTPUTS.items()
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            sensor_key: selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Required("skip_firmware_check", default=False): bool,
        }
    )


## @brief Builds the form for an IR-controlled TV (beta).
#  @param defaults Optional initial values of the TV.
#  @return Voluptuous schema with name, remote model and IR output.
def tv_schema(defaults=None):
    """Build the TV remote form."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required("name", default=defaults.get("name", "")): str,
            vol.Required(
                "preset", default=defaults.get("preset", TV_DEFAULT_PRESET)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=preset.id, label=preset.name)
                        for preset in TV_PRESETS.values()
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            _required(
                "ir_output",
                str(ir_output_gpio(defaults["ir_output"])) if "ir_output" in defaults else None,
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=str(gpio), label=label)
                        for gpio, label in IR_OUTPUTS.items()
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required("skip_firmware_check", default=False): bool,
        }
    )


## @brief Builds the form of a motorized window (WINDOW scenario pair).
#  @param defaults Optional initial values of the window.
#  @return Voluptuous schema with name, input pair, type, travel time and outputs.
def window_schema(defaults=None):
    """Build the window form."""
    defaults = defaults or {}
    open_outputs = mask_outputs(int(defaults.get("open_mask", 0)))
    close_outputs = mask_outputs(int(defaults.get("close_mask", 0)))
    numbers = selector.NumberSelectorConfig(min=1, max=NUMBER_OUTPUTS, step=1, mode=selector.NumberSelectorMode.BOX)
    return vol.Schema(
        {
            vol.Required("name", default=defaults.get("name", "")): str,
            vol.Required("open_input", default=str(defaults.get("open_input", 1))): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=str(i), label=f"IN {i} abre / IN {i + 1} fecha"
                        )
                        for i in range(1, NUMBER_INPUTS, 2)
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                "device_class", default=defaults.get("device_class", WINDOW_DEFAULT_CLASS)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=key, label=label)
                        for key, label in WINDOW_CLASSES.items()
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                "travel_time", default=defaults.get("travel_time", WINDOW_DEFAULT_TRAVEL_S)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=WINDOW_MIN_TRAVEL_S,
                    max=WINDOW_MAX_TRAVEL_S,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                "travel_time_close",
                default=defaults.get("travel_time_close", defaults.get("travel_time", WINDOW_DEFAULT_TRAVEL_S)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=WINDOW_MIN_TRAVEL_S,
                    max=WINDOW_MAX_TRAVEL_S,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required("source", default=WINDOW_SOURCE_READ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[WINDOW_SOURCE_READ, WINDOW_SOURCE_WRITE, WINDOW_SOURCE_MANUAL],
                    translation_key="window_source",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(
                "open_output", default=open_outputs[0] if open_outputs else 1
            ): selector.NumberSelector(numbers),
            vol.Required(
                "close_output", default=close_outputs[0] if close_outputs else 2
            ): selector.NumberSelector(numbers),
        }
    )


## @brief Builds the form of an alarm or contact sensor on one input.
#  @param defaults Optional initial values of the sensor.
#  @return Voluptuous schema with name, input, contact, type, count and the scenario option.
def input_sensor_schema(defaults=None):
    """Build the input sensor form."""
    defaults = defaults or {}
    return vol.Schema(
        {
            vol.Required("name", default=defaults.get("name", "")): str,
            vol.Required("input", default=str(defaults.get("input", 1))): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=str(i), label=f"IN {i}")
                        for i in range(1, NUMBER_INPUTS + 1)
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required("contact", default=defaults.get("contact", CONTACT_NC)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(SENSOR_CONTACTS),
                    translation_key="sensor_contact",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(
                "device_class", default=defaults.get("device_class", SENSOR_DEFAULT_CLASS)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=key, label=label)
                        for key, label in SENSOR_CLASSES.items()
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required("count", default=int(defaults.get("count", 1) or 1)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=20, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required("scenario", default=SCENARIO_KEEP): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(SENSOR_SCENARIOS),
                    translation_key="sensor_scenario",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional("output", default=int(defaults.get("output", 1) or 1)): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=NUMBER_OUTPUTS, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                "time", default=float(defaults.get("time", SENSOR_DEFAULT_TIME_S))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=SENSOR_MIN_TIME_S,
                    max=SENSOR_MAX_TIME_S,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )


## @brief Builds the remote-model form of a brand with more than one protocol variant.
#  @param brand Selected brand value.
#  @param default Model shown first.
#  @return Voluptuous schema with the model selector.
def ac_model_schema(brand, default=None):
    """Build the remote model form."""
    protocol = get_protocol(brand)
    return vol.Schema(
        {
            vol.Required(
                "model", default=protocol.resolve_model(default)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(protocol.models),
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        }
    )


## @brief Guides initial configuration of a controller and its pulse meters.
class SmartCloudAgeConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a SmartCloudAge controller and its pulse meters."""

    VERSION = 1

    def __init__(self):
        ## @brief Initializes the temporary controller configuration.
        self._device = None

    ## @brief Collects and validates the controller's primary settings.
    #  @param user_input Values submitted by the user, or @c None on first display.
    #  @return A form, the meter step, an abort result or a completed entry.
    async def async_step_user(self, user_input=None):
        """Configure the controller."""
        if user_input is not None:
            await self.async_set_unique_id(user_input["device_id"])
            self._abort_if_unique_id_configured()
            configure_meter = user_input.pop("configure_meter")
            self._device = {
                "device_id": user_input["device_id"],
                "outputs": user_input["outputs"],
                "alias": user_input.get("alias") or user_input["device_id"],
                "meters": [],
            }
            if configure_meter:
                return await self.async_step_meter()
            return self._create_entry()
        return self.async_show_form(step_id="user", data_schema=device_schema())

    ## @brief Collects one or more pulse-meter definitions.
    #  @param user_input Submitted meter values, or @c None on first display.
    #  @return The meter form or a completed configuration entry.
    async def async_step_meter(self, user_input=None):
        """Configure one or more accumulated pulse meters."""
        errors = {}
        if user_input is not None:
            if any(
                meter["channel"] == user_input["channel"]
                for meter in self._device["meters"]
            ):
                errors["channel"] = "channel_already_configured"
            elif user_input["factor"] <= 0:
                errors["factor"] = "factor_must_be_positive"
            else:
                add_another = user_input.pop("add_another")
                self._device["meters"].append(user_input)
                if not add_another:
                    return self._create_entry()
        return self.async_show_form(
            step_id="meter",
            data_schema=meter_schema(),
            errors=errors,
        )

    ## @brief Creates the Home Assistant entry from the collected controller data.
    #  @return Completed configuration-flow result.
    def _create_entry(self):
        return self.async_create_entry(
            title=self._device["alias"],
            data={"devices": [self._device]},
        )

    @staticmethod
    @callback
    ## @brief Creates the options flow associated with an existing entry.
    #  @param config_entry Existing entry supplied by Home Assistant.
    #  @return New SmartCloudAge options-flow instance.
    def async_get_options_flow(config_entry):
        return SmartCloudAgeOptionsFlow()


## @brief Manages pulse meters belonging to an existing controller.
class SmartCloudAgeOptionsFlow(config_entries.OptionsFlow):
    """Add, edit or delete pulse meters on an existing device."""

    def __init__(self):
        ## @brief Initializes the editable device list and meter selection.
        self._devices = None
        self._meter_index = None
        self._ac_index = None
        self._ac_draft = None
        self._tv_index = None
        self._window_index = None
        self._sensor_index = None

    ## @brief Displays the available meter-management operations.
    #  @param user_input Menu input supplied by Home Assistant.
    #  @return Options-flow menu.
    async def async_step_init(self, user_input=None):
        """Show the available options."""
        if self._devices is None:
            source = self.config_entry.options or self.config_entry.data
            self._devices = [
                {
                    **device,
                    "meters": list(device.get("meters", [])),
                    "air_conditioners": [
                        dict(unit) for unit in device.get("air_conditioners", [])
                    ],
                    "tv_remotes": [dict(tv) for tv in device.get("tv_remotes", [])],
                    "windows": [dict(window) for window in device.get("windows", [])],
                    "input_sensors": [dict(sensor) for sensor in device.get("input_sensors", [])],
                }
                for device in source.get("devices", [])
            ]
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "add_meter",
                "edit_meter",
                "delete_meter",
                "add_ac",
                "edit_ac",
                "delete_ac",
                "add_tv",
                "edit_tv",
                "delete_tv",
                "add_window",
                "edit_window",
                "delete_window",
                "add_sensor",
                "edit_sensor",
                "delete_sensor",
                "led_strip",
                "mqtt_key",
                "finish",
            ],
        )

    ## @brief Validates, adds and persists a new pulse meter.
    #  @param user_input Submitted meter values, or @c None on first display.
    #  @return Meter form or completed options entry.
    async def async_step_add_meter(self, user_input=None):
        """Add and immediately persist a meter."""
        errors = {}
        if user_input is not None:
            meters = self._devices[0].setdefault("meters", [])
            if any(meter["channel"] == user_input["channel"] for meter in meters):
                errors["channel"] = "channel_already_configured"
            elif user_input["factor"] <= 0:
                errors["factor"] = "factor_must_be_positive"
            else:
                meters.append(user_input)
                return self._save_options()
        return self.async_show_form(
            step_id="add_meter",
            data_schema=meter_schema(include_add_another=False),
            errors=errors,
        )

    ## @brief Builds labels for the currently configured meters.
    #  @return Mapping from meter index to a human-readable channel and name.
    def _meter_choices(self):
        """Return configured meters as selector choices."""
        meters = self._devices[0].get("meters", [])
        return {
            index: f"Canal {meter['channel']} — {meter.get('name', 'Medidor')}"
            for index, meter in enumerate(meters)
        }

    ## @brief Lets the user select a configured meter for editing.
    #  @param user_input Selected meter index, or @c None on first display.
    #  @return Selection form, edit form or abort result.
    async def async_step_edit_meter(self, user_input=None):
        """Choose an existing meter to edit."""
        meters = self._devices[0].get("meters", [])
        if not meters:
            return self.async_abort(reason="no_meters_configured")
        if user_input is not None:
            self._meter_index = int(user_input["meter"])
            return await self.async_step_edit_meter_details()
        return self.async_show_form(
            step_id="edit_meter",
            data_schema=vol.Schema(
                {vol.Required("meter"): vol.In(self._meter_choices())}
            ),
        )

    ## @brief Validates and persists changes to the selected meter.
    #  @param user_input Updated meter values, or @c None on first display.
    #  @return Edit form or completed options entry.
    async def async_step_edit_meter_details(self, user_input=None):
        """Edit and immediately persist a configured meter."""
        meters = self._devices[0]["meters"]
        current = meters[self._meter_index]
        errors = {}
        if user_input is not None:
            if any(
                index != self._meter_index
                and meter["channel"] == user_input["channel"]
                for index, meter in enumerate(meters)
            ):
                errors["channel"] = "channel_already_configured"
            elif user_input["factor"] <= 0:
                errors["factor"] = "factor_must_be_positive"
            else:
                meters[self._meter_index] = user_input
                self._meter_index = None
                return self._save_options()
        return self.async_show_form(
            step_id="edit_meter_details",
            data_schema=meter_schema(current, include_add_another=False),
            errors=errors,
        )

    ## @brief Lets the user choose a configured meter for deletion.
    #  @param user_input Selected meter index, or @c None on first display.
    #  @return Selection form, confirmation form or abort result.
    async def async_step_delete_meter(self, user_input=None):
        """Choose an existing meter to delete."""
        meters = self._devices[0].get("meters", [])
        if not meters:
            return self.async_abort(reason="no_meters_configured")
        if user_input is not None:
            self._meter_index = int(user_input["meter"])
            return await self.async_step_confirm_delete_meter()
        return self.async_show_form(
            step_id="delete_meter",
            data_schema=vol.Schema(
                {vol.Required("meter"): vol.In(self._meter_choices())}
            ),
        )

    ## @brief Confirms deletion and removes the selected meter entity.
    #  @param user_input Confirmation submitted by the user.
    #  @return Confirmation form or completed options entry.
    async def async_step_confirm_delete_meter(self, user_input=None):
        """Confirm and delete the selected meter."""
        meters = self._devices[0]["meters"]
        meter = meters[self._meter_index]

        if user_input is not None and user_input["confirm"]:
            device_id = self._devices[0].get("device_id")
            channel = int(meter["channel"])
            unique_id = f"smartcloudage_{device_id}_pulse_{channel}"
            entity_registry = er.async_get(self.hass)
            entity_id = entity_registry.async_get_entity_id(
                "sensor", DOMAIN, unique_id
            )
            if entity_id is not None:
                entity_registry.async_remove(entity_id)

            meters.pop(self._meter_index)
            self._meter_index = None
            return self._save_options()

        placeholders = {
            "meter": meter.get("name", "Medidor"),
            "channel": str(meter["channel"]),
        }
        return self.async_show_form(
            step_id="confirm_delete_meter",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            description_placeholders=placeholders,
        )

    ## @brief Builds labels for the configured air conditioners.
    #  @return Mapping from A/C index to its name and brand.
    def _ac_choices(self):
        """Return configured air conditioners as selector choices."""
        units = self._devices[0].get("air_conditioners", [])
        return {
            index: f"{unit['name']} — {brand_name(get_protocol(unit['brand']).brand)}"
            for index, unit in enumerate(units)
        }

    ## @brief Starts the form for a new air conditioner.
    #  @param user_input Unused menu input.
    #  @return Air conditioner form.
    async def async_step_add_ac(self, user_input=None):
        """Add an air conditioner controlled by the IR emitter."""
        self._ac_index = None
        return await self.async_step_ac()

    ## @brief Lets the user select a configured air conditioner for editing.
    #  @param user_input Selected A/C index, or @c None on first display.
    #  @return Selection form, A/C form or abort result.
    async def async_step_edit_ac(self, user_input=None):
        """Choose an existing air conditioner to edit."""
        if not self._devices[0].get("air_conditioners"):
            return self.async_abort(reason="no_acs_configured")
        if user_input is not None:
            self._ac_index = int(user_input["air_conditioner"])
            return await self.async_step_ac()
        return self.async_show_form(
            step_id="edit_ac",
            data_schema=vol.Schema(
                {vol.Required("air_conditioner"): vol.In(self._ac_choices())}
            ),
        )

    ## @brief Collects name, brand, IR output and room sensor of an air conditioner.
    #  @param user_input Submitted values, or @c None on first display.
    #  @return A/C form, model form or completed options entry.
    async def async_step_ac(self, user_input=None):
        """Configure an air conditioner."""
        units = self._devices[0].setdefault("air_conditioners", [])
        current = units[self._ac_index] if self._ac_index is not None else {}
        errors = {}
        if user_input is not None:
            if not user_input["name"].strip():
                errors["name"] = "name_required"
            elif not user_input.get("skip_firmware_check") and (
                probe := await self._async_probe_ir()
            ) != IR_SEGMENTS:
                errors["base"] = FIRMWARE_ERRORS[probe]
            else:
                self._ac_draft = {
                    "id": current.get("id") or uuid.uuid4().hex[:8],
                    "name": user_input["name"].strip(),
                    "brand": user_input["brand"],
                    "model": current.get("model", "")
                    if current.get("brand") == user_input["brand"]
                    else "",
                    "ir_output": int(user_input["ir_output"]),
                    "temperature_sensor": user_input.get("temperature_sensor") or None,
                }
                if len(get_protocol(user_input["brand"]).models) > 1:
                    return await self.async_step_ac_model()
                self._ac_draft["model"] = get_protocol(user_input["brand"]).default_model
                return self._save_ac()
        return self.async_show_form(
            step_id="ac",
            data_schema=self.add_suggested_values_to_schema(ac_schema(current), user_input or {})
            if user_input
            else ac_schema(current),
            errors=errors,
            description_placeholders={"controller": self._devices[0].get("alias") or ""},
        )

    ## @brief Asks the controller whether its firmware sends segmented IR frames.
    #  @return Probe result from @ref IrSender.async_probe.
    async def _async_probe_ir(self):
        """Query the IR status of the controller (command 32, read)."""
        device_id = self._devices[0].get("device_id")
        senders = (
            self.hass.data.get(DOMAIN, {})
            .get(self.config_entry.entry_id, {})
            .get("ir_senders", {})
        )
        sender = senders.get(device_id)
        if sender is not None:
            return await sender.async_probe()
        sender = IrSender(self.hass, device_id)
        try:
            return await sender.async_probe()
        finally:
            sender.async_stop()

    ## @brief Collects the remote model of brands with several protocol variants.
    #  @param user_input Selected model, or @c None on first display.
    #  @return Model form or completed options entry.
    async def async_step_ac_model(self, user_input=None):
        """Choose the remote control model."""
        if user_input is not None:
            self._ac_draft["model"] = user_input["model"]
            return self._save_ac()
        return self.async_show_form(
            step_id="ac_model",
            data_schema=ac_model_schema(self._ac_draft["brand"], self._ac_draft["model"]),
            description_placeholders={"brand": brand_name(get_protocol(self._ac_draft["brand"]).brand)},
        )

    ## @brief Stores the air conditioner being added or edited.
    #  @return Completed options-flow result.
    def _save_ac(self):
        units = self._devices[0].setdefault("air_conditioners", [])
        if self._ac_index is None:
            units.append(self._ac_draft)
        else:
            units[self._ac_index] = self._ac_draft
        self._ac_index = None
        self._ac_draft = None
        return self._save_options()

    ## @brief Lets the user choose a configured air conditioner for deletion.
    #  @param user_input Selected A/C index, or @c None on first display.
    #  @return Selection form, confirmation form or abort result.
    async def async_step_delete_ac(self, user_input=None):
        """Choose an existing air conditioner to delete."""
        if not self._devices[0].get("air_conditioners"):
            return self.async_abort(reason="no_acs_configured")
        if user_input is not None:
            self._ac_index = int(user_input["air_conditioner"])
            return await self.async_step_confirm_delete_ac()
        return self.async_show_form(
            step_id="delete_ac",
            data_schema=vol.Schema(
                {vol.Required("air_conditioner"): vol.In(self._ac_choices())}
            ),
        )

    ## @brief Confirms deletion and removes the air conditioner device.
    #  @param user_input Confirmation submitted by the user.
    #  @return Confirmation form or completed options entry.
    async def async_step_confirm_delete_ac(self, user_input=None):
        """Confirm and delete the selected air conditioner."""
        units = self._devices[0]["air_conditioners"]
        unit = units[self._ac_index]

        if user_input is not None and user_input["confirm"]:
            device_id = self._devices[0].get("device_id")
            device = find_device(self.hass, self.config_entry.entry_id, f"{device_id}_ac_{unit['id']}")
            if device is not None:
                dr.async_get(self.hass).async_remove_device(device.id)
            units.pop(self._ac_index)
            self._ac_index = None
            return self._save_options()

        return self.async_show_form(
            step_id="confirm_delete_ac",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            description_placeholders={"name": unit["name"]},
        )

    # ------------------------------------------------------------------
    # TV remotes (beta)
    # ------------------------------------------------------------------

    ## @brief Builds labels for the configured TVs.
    #  @return Mapping from TV index to its name and remote model.
    def _tv_choices(self):
        """Return configured TVs as selector choices."""
        return {
            index: f"{tv['name']} — {tv_preset(tv.get('preset')).name}"
            for index, tv in enumerate(self._devices[0].get("tv_remotes", []))
        }

    ## @brief Starts the form for a new TV.
    async def async_step_add_tv(self, user_input=None):
        """Add a TV controlled by the IR emitter."""
        self._tv_index = None
        return await self.async_step_tv()

    ## @brief Lets the user select a configured TV for editing.
    async def async_step_edit_tv(self, user_input=None):
        """Choose an existing TV to edit."""
        if not self._devices[0].get("tv_remotes"):
            return self.async_abort(reason="no_tvs_configured")
        if user_input is not None:
            self._tv_index = int(user_input["tv_remote"])
            return await self.async_step_tv()
        return self.async_show_form(
            step_id="edit_tv",
            data_schema=vol.Schema({vol.Required("tv_remote"): vol.In(self._tv_choices())}),
        )

    ## @brief Collects name, remote model and IR output of a TV.
    #  @param user_input Submitted values, or @c None on first display.
    #  @return TV form or completed options entry.
    async def async_step_tv(self, user_input=None):
        """Configure a TV."""
        tvs = self._devices[0].setdefault("tv_remotes", [])
        current = tvs[self._tv_index] if self._tv_index is not None else {}
        errors = {}
        if user_input is not None:
            if not user_input["name"].strip():
                errors["name"] = "name_required"
            elif not user_input.get("skip_firmware_check") and (
                probe := await self._async_probe_ir()
            ) not in (IR_SEGMENTS, IR_NO_SEGMENTS):
                # TV frames need command 32 only, not the segmented A/C frames.
                errors["base"] = FIRMWARE_ERRORS[probe]
            else:
                tv = {
                    "id": current.get("id") or uuid.uuid4().hex[:8],
                    "name": user_input["name"].strip(),
                    "preset": user_input["preset"],
                    "ir_output": int(user_input["ir_output"]),
                }
                if self._tv_index is None:
                    tvs.append(tv)
                else:
                    tvs[self._tv_index] = tv
                self._tv_index = None
                return self._save_options()
        return self.async_show_form(
            step_id="tv",
            data_schema=self.add_suggested_values_to_schema(tv_schema(current), user_input or {})
            if user_input
            else tv_schema(current),
            errors=errors,
            description_placeholders={"controller": self._devices[0].get("alias") or ""},
        )

    ## @brief Lets the user choose a configured TV for deletion.
    async def async_step_delete_tv(self, user_input=None):
        """Choose an existing TV to delete."""
        if not self._devices[0].get("tv_remotes"):
            return self.async_abort(reason="no_tvs_configured")
        if user_input is not None:
            self._tv_index = int(user_input["tv_remote"])
            return await self.async_step_confirm_delete_tv()
        return self.async_show_form(
            step_id="delete_tv",
            data_schema=vol.Schema({vol.Required("tv_remote"): vol.In(self._tv_choices())}),
        )

    ## @brief Confirms deletion and removes the TV device.
    async def async_step_confirm_delete_tv(self, user_input=None):
        """Confirm and delete the selected TV."""
        tvs = self._devices[0]["tv_remotes"]
        tv = tvs[self._tv_index]
        if user_input is not None and user_input["confirm"]:
            device_id = self._devices[0].get("device_id")
            device = find_device(self.hass, self.config_entry.entry_id, f"{device_id}_tv_{tv['id']}")
            if device is not None:
                dr.async_get(self.hass).async_remove_device(device.id)
            tvs.pop(self._tv_index)
            self._tv_index = None
            return self._save_options()
        return self.async_show_form(
            step_id="confirm_delete_tv",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            description_placeholders={"name": tv["name"]},
        )

    # ------------------------------------------------------------------
    # Motorized windows (WINDOW scenario pair)
    # ------------------------------------------------------------------

    ## @brief Builds labels for the configured windows.
    def _window_choices(self):
        """Return configured windows as selector choices."""
        return {
            index: f"{window['name']} — IN {window['open_input']} / IN {int(window['open_input']) + 1}"
            for index, window in enumerate(self._devices[0].get("windows", []))
        }

    ## @brief Starts the form for a new window.
    async def async_step_add_window(self, user_input=None):
        """Add a motorized window."""
        self._window_index = None
        return await self.async_step_window()

    ## @brief Lets the user select a configured window for editing.
    async def async_step_edit_window(self, user_input=None):
        """Choose an existing window to edit."""
        if not self._devices[0].get("windows"):
            return self.async_abort(reason="no_windows_configured")
        if user_input is not None:
            self._window_index = int(user_input["window"])
            return await self.async_step_window()
        return self.async_show_form(
            step_id="edit_window",
            data_schema=vol.Schema({vol.Required("window"): vol.In(self._window_choices())}),
        )

    ## @brief Collects a window and finds its outputs (read, write or typed in).
    #  @param user_input Submitted values, or @c None on first display.
    #  @return Window form or completed options entry.
    async def async_step_window(self, user_input=None):
        """Configure a motorized window."""
        windows = self._devices[0].setdefault("windows", [])
        current = windows[self._window_index] if self._window_index is not None else {}
        errors = {}
        if user_input is not None:
            open_input = int(user_input["open_input"])
            open_output = int(user_input["open_output"])
            close_output = int(user_input["close_output"])
            travel = float(user_input["travel_time"])
            source = user_input["source"]
            taken = {
                int(w["open_input"])
                for i, w in enumerate(windows)
                if i != self._window_index
            }
            masks = None
            if not user_input["name"].strip():
                errors["name"] = "name_required"
            elif open_input in taken:
                errors["open_input"] = "window_inputs_in_use"
            elif source != WINDOW_SOURCE_READ and open_output == close_output:
                errors["base"] = "window_same_output"
            elif source == WINDOW_SOURCE_MANUAL:
                masks = (output_mask(open_output), output_mask(close_output))
            else:
                result, details, error = await self._async_window_outputs(
                    source, open_input, open_output, close_output,
                    max(travel, float(user_input.get("travel_time_close") or travel)),
                )
                if error:
                    errors["base"] = error
                else:
                    masks = (details["open_mask"], details["close_mask"])
            if not errors and masks is not None:
                window = {
                    "id": current.get("id") or uuid.uuid4().hex[:8],
                    "name": user_input["name"].strip(),
                    "open_input": open_input,
                    "open_mask": masks[0],
                    "close_mask": masks[1],
                    "travel_time": travel,
                    "travel_time_close": float(user_input.get("travel_time_close") or travel),
                    "device_class": user_input["device_class"],
                }
                if self._window_index is None:
                    windows.append(window)
                else:
                    windows[self._window_index] = window
                self._window_index = None
                return self._save_options()
        return self.async_show_form(
            step_id="window",
            data_schema=self.add_suggested_values_to_schema(window_schema(current), user_input)
            if user_input
            else window_schema(current),
            errors=errors,
            description_placeholders={"controller": self._devices[0].get("alias") or ""},
        )

    ## @brief Reads (or writes, then reads back) the WINDOW scenarios of an input pair.
    #  @return (result, details, form error or None).
    async def _async_window_outputs(self, source, open_input, open_output, close_output, travel):
        client = ScenarioClient(self.hass, self._devices[0].get("device_id"))
        try:
            if source == WINDOW_SOURCE_WRITE:
                # Keep the debounce and invert the inputs already have.
                previous = []
                for index in (open_input, open_input + 1):
                    answered, scenario = await client.async_read(index)
                    if not answered:
                        return WINDOW_NO_RESPONSE, {}, WINDOW_ERRORS[WINDOW_NO_RESPONSE]
                    previous.append(scenario or {})
                if not await async_configure_window(
                    client, open_input, open_output, close_output, travel, previous
                ):
                    return WINDOW_NO_RESPONSE, {}, "window_write_failed"
            # Read back: what counts is what the controller has stored.
            result, details = await async_probe_window(client, open_input)
            if result != WINDOW_OK:
                return result, {}, WINDOW_ERRORS[result]
            return result, details, None
        finally:
            client.async_stop()

    ## @brief Lets the user choose a configured window for deletion.
    async def async_step_delete_window(self, user_input=None):
        """Choose an existing window to delete."""
        if not self._devices[0].get("windows"):
            return self.async_abort(reason="no_windows_configured")
        if user_input is not None:
            self._window_index = int(user_input["window"])
            return await self.async_step_confirm_delete_window()
        return self.async_show_form(
            step_id="delete_window",
            data_schema=vol.Schema({vol.Required("window"): vol.In(self._window_choices())}),
        )

    ## @brief Confirms deletion and removes the window device.
    #  The scenarios on the controller are left as they are.
    async def async_step_confirm_delete_window(self, user_input=None):
        """Confirm and delete the selected window."""
        windows = self._devices[0]["windows"]
        window = windows[self._window_index]
        if user_input is not None and user_input["confirm"]:
            device_id = self._devices[0].get("device_id")
            device = find_device(self.hass, self.config_entry.entry_id, f"{device_id}_window_{window['id']}")
            if device is not None:
                dr.async_get(self.hass).async_remove_device(device.id)
            windows.pop(self._window_index)
            self._window_index = None
            return self._save_options()
        return self.async_show_form(
            step_id="confirm_delete_window",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            description_placeholders={"name": window["name"]},
        )

    # ------------------------------------------------------------------
    # Alarm and contact sensors on the inputs (NC infrared sensors in series)
    # ------------------------------------------------------------------

    ## @brief Builds labels for the configured input sensors.
    def _sensor_choices(self):
        """Return configured input sensors as selector choices."""
        return {
            index: f"{sensor['name']} — IN {sensor['input']}"
            for index, sensor in enumerate(self._devices[0].get("input_sensors", []))
        }

    ## @brief Starts the form for a new input sensor.
    async def async_step_add_sensor(self, user_input=None):
        """Add an alarm or contact sensor."""
        self._sensor_index = None
        return await self.async_step_sensor()

    ## @brief Lets the user select a configured input sensor for editing.
    async def async_step_edit_sensor(self, user_input=None):
        """Choose an existing input sensor to edit."""
        if not self._devices[0].get("input_sensors"):
            return self.async_abort(reason="no_sensors_configured")
        if user_input is not None:
            self._sensor_index = int(user_input["sensor"])
            return await self.async_step_sensor()
        return self.async_show_form(
            step_id="edit_sensor",
            data_schema=vol.Schema({vol.Required("sensor"): vol.In(self._sensor_choices())}),
        )

    ## @brief Collects an input sensor and, if asked, writes the input scenario.
    #  @param user_input Submitted values, or @c None on first display.
    #  @return Sensor form or completed options entry.
    async def async_step_sensor(self, user_input=None):
        """Configure an alarm or contact sensor."""
        sensors = self._devices[0].setdefault("input_sensors", [])
        current = sensors[self._sensor_index] if self._sensor_index is not None else {}
        errors = {}
        if user_input is not None:
            number = int(user_input["input"])
            window_inputs = set()
            for window in self._devices[0].get("windows", []):
                window_inputs |= {int(window["open_input"]), int(window["open_input"]) + 1}
            taken = {int(s["input"]) for i, s in enumerate(sensors) if i != self._sensor_index}
            scenario = user_input.get("scenario", SCENARIO_KEEP)
            output = int(user_input.get("output") or 0)
            time_s = float(user_input.get("time") or SENSOR_DEFAULT_TIME_S)
            if not user_input["name"].strip():
                errors["name"] = "name_required"
            elif number in window_inputs:
                errors["input"] = "sensor_input_window"
            elif number in taken:
                errors["input"] = "sensor_input_in_use"
            elif scenario == SCENARIO_PRESENCE_OUTPUT and not output:
                errors["output"] = "sensor_output_required"
            elif scenario != SCENARIO_KEEP:
                client = ScenarioClient(self.hass, self._devices[0].get("device_id"))
                try:
                    error = await async_write_sensor_scenario(
                        client, number, user_input["contact"], scenario, output, time_s
                    )
                finally:
                    client.async_stop()
                if error:
                    errors["base"] = error
            if not errors:
                sensor = {
                    "id": current.get("id") or uuid.uuid4().hex[:8],
                    "name": user_input["name"].strip(),
                    "input": number,
                    "contact": user_input["contact"],
                    "device_class": user_input["device_class"],
                    "count": int(user_input.get("count") or 1),
                }
                if scenario == SCENARIO_PRESENCE_OUTPUT:
                    sensor.update({"output": output, "time": time_s})
                if self._sensor_index is None:
                    sensors.append(sensor)
                else:
                    sensors[self._sensor_index] = sensor
                self._sensor_index = None
                return self._save_options()
        return self.async_show_form(
            step_id="sensor",
            data_schema=self.add_suggested_values_to_schema(input_sensor_schema(current), user_input)
            if user_input
            else input_sensor_schema(current),
            errors=errors,
            description_placeholders={"controller": self._devices[0].get("alias") or ""},
        )

    ## @brief Lets the user choose a configured input sensor for deletion.
    async def async_step_delete_sensor(self, user_input=None):
        """Choose an existing input sensor to delete."""
        if not self._devices[0].get("input_sensors"):
            return self.async_abort(reason="no_sensors_configured")
        if user_input is not None:
            self._sensor_index = int(user_input["sensor"])
            return await self.async_step_confirm_delete_sensor()
        return self.async_show_form(
            step_id="delete_sensor",
            data_schema=vol.Schema({vol.Required("sensor"): vol.In(self._sensor_choices())}),
        )

    ## @brief Confirms deletion and removes the sensor device.
    #  The scenario on the controller is left as it is.
    async def async_step_confirm_delete_sensor(self, user_input=None):
        """Confirm and delete the selected input sensor."""
        sensors = self._devices[0]["input_sensors"]
        sensor = sensors[self._sensor_index]
        if user_input is not None and user_input["confirm"]:
            device_id = self._devices[0].get("device_id")
            device = find_device(self.hass, self.config_entry.entry_id, f"{device_id}_input_{sensor['id']}")
            if device is not None:
                dr.async_get(self.hass).async_remove_device(device.id)
            sensors.pop(self._sensor_index)
            self._sensor_index = None
            return self._save_options()
        return self.async_show_form(
            step_id="confirm_delete_sensor",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            description_placeholders={"name": sensor["name"]},
        )

    ## @brief Closes the options flow without changing the working data.
    #  @param user_input Unused menu input.
    #  @return Completed options entry.
    async def async_step_led_strip(self, user_input=None):
        """LED strip on PWM1/PWM2: shows the dimmer state; the outputs are set up in the SCA Command."""
        if user_input is not None:
            return await self.async_step_init()
        device = self._devices[0]
        device_id = device.get("device_id") or ""
        entry_data = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id, {})
        controller = entry_data.get("pwm", {}).get(device_id)
        temporary = controller is None
        if temporary:
            controller = PwmController(
                self.hass, device_id, device.get("alias") or device_id, device.get("signature")
            )
        answered = await controller.async_refresh()
        if temporary:
            controller.async_stop()
        state = controller.state if answered else None
        registry = er.async_get(self.hass)
        lights = {
            number: registry.async_get_entity_id("light", DOMAIN, f"smartcloudage_{device_id}_pwm{number}_light")
            for number in pwm_dimmer_channels(state)
        }
        missing = [number for number, entity_id in lights.items() if entity_id is None or temporary]
        if missing:
            # Configured in the SCA Command but no light yet: create it now instead of at the next probe.
            self.hass.data.setdefault(DOMAIN, {}).setdefault(PWM_CACHE, {})[device_id] = state
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        pt = (self.hass.config.language or "").lower().startswith("pt")
        return self.async_show_form(
            step_id="led_strip",
            data_schema=vol.Schema({}),
            description_placeholders={"status": pwm_status_text(state, lights, missing, pt)},
        )

    ## @brief Key of the encrypted messages (firmware 2.0.26a+); the saved one is never shown.
    async def async_step_mqtt_key(self, user_input=None):
        """Set or remove the MQTT key of the controller."""
        device = self._devices[0]
        errors = {}
        if user_input is not None:
            text = user_input.get("mqtt_key", "").strip()
            if user_input.get("remove_key"):
                device.pop("mqtt_key", None)
                return self._save_options()
            if key_text_valid(text):
                device["mqtt_key"] = text
                return self._save_options()
            errors["mqtt_key"] = "mqtt_key_invalid"
        schema = {
            vol.Optional("mqtt_key"): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            )
        }
        if device.get("mqtt_key"):
            schema[vol.Optional("remove_key", default=False)] = bool
        pt = (self.hass.config.language or "").lower().startswith("pt")
        if device.get("mqtt_key"):
            status = "há uma chave salva" if pt else "a key is saved"
        else:
            status = "sem chave" if pt else "no key"
        return self.async_show_form(
            step_id="mqtt_key",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"controller": device.get("alias") or device.get("device_id") or "", "status": status},
        )

    async def async_step_finish(self, user_input=None):
        """Save unchanged options and close the flow."""
        return self._save_options()

    ## @brief Persists the current device list.
    #  @return Completed options-flow result.
    def _save_options(self):
        """Persist the current device list and close the options flow."""
        return self.async_create_entry(title="", data={"devices": self._devices})
