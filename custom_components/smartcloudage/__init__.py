"""SmartCloudAge integration."""

from datetime import datetime, timedelta
import json
import logging
import re

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from . import secure_mqtt as mqtt
from .air_conditioner import build_air_conditioners
from .demand import DEMAND_CACHE, REPROBE_INTERVAL, DemandController, async_probe
from .input_sensor import build_input_sensors
from .pwm import PWM_CACHE, PwmController
from .pwm import async_probe as async_probe_pwm
from .pwm_protocol import channels as pwm_channels, dimmer_channels as pwm_dimmer_channels
from .tv_remote import build_tv_remotes
from .window import build_windows

DOMAIN = "smartcloudage"
PLATFORMS = ["switch", "sensor", "climate", "remote", "button", "cover", "binary_sensor", "number", "light"]
SYNC_RTC_INTERVAL = 5
CONFIG_DATE_TIME_ENUM = 9
WRITE = 1

_LOGGER = logging.getLogger(__name__)


## @brief Builds the command used to synchronize a controller's real-time clock.
#  @param device_id Unique identifier of the target SmartCloudAge controller.
#  @param signature Optional command signature; defaults to @p device_id.
#  @return Dictionary containing the command, current local date/time and signature.
def build_datetime_payload(device_id, signature=None):
    """Build the controller RTC synchronization command."""
    now = datetime.now()
    if not signature:
        signature = device_id
    return {
        "command": CONFIG_DATE_TIME_ENUM,
        "payload": {
            "datetime": {
                "day": now.day,
                "mon": now.month,
                "year": now.year,
                "hour": now.hour,
                "min": now.minute,
                "sec": now.second,
            }
        },
        "type": WRITE,
        "signature": signature,
    }


## @brief Sets up a SmartCloudAge configuration entry.
#  @param hass Active Home Assistant instance.
#  @param entry SmartCloudAge configuration entry being loaded.
#  @return @c True after platforms and periodic RTC synchronization are registered.
async def async_setup_entry(hass, entry):
    """Set up SmartCloudAge from a config entry."""
    devices = entry.options.get("devices", entry.data.get("devices", []))
    mqtt.set_keys(hass, devices)
    senders, air_conditioners = build_air_conditioners(hass, devices)
    tv_remotes = build_tv_remotes(hass, devices, senders)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "ir_senders": senders,
        "air_conditioners": air_conditioners,
        "tv_remotes": tv_remotes,
        "windows": build_windows(hass, devices),
        "input_sensors": build_input_sensors(hass, devices),
    }

    # Demand controller (firmware 2.0.15a+): only controllers that answered command 35 with loads get
    # entities. The last state of each one is cached, so a reload creates them at once; the others are
    # asked in the background and, when one answers, the entry reloads with its entities.
    cache = hass.data[DOMAIN].setdefault(DEMAND_CACHE, {})
    demand = {}
    for device in devices:
        device_id = device.get("device_id")
        if device_id not in cache:
            continue
        controller = DemandController(hass, device_id, device.get("alias") or device_id, device.get("signature"))
        controller.state = cache[device_id]
        controller.cache = cache
        # Loads added, removed or renamed on the controller: rebuild the entities.
        controller.on_layout_change = lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
        await controller.async_start()
        controller.start_polling()
        hass.async_create_task(controller.async_refresh())
        demand[device_id] = controller
    hass.data[DOMAIN][entry.entry_id]["demand"] = demand

    # PWM dimmer (firmware 2.0.19j): a light per PWM output in dimmer mode, same cache-then-probe scheme.
    pwm_cache = hass.data[DOMAIN].setdefault(PWM_CACHE, {})
    # After a restart of Home Assistant the cache is empty: the lights already in the entity registry
    # come back at once (state read right after), instead of waiting for the probe.
    entity_registry = er.async_get(hass)
    for device in devices:
        device_id = device.get("device_id")
        if not device_id or device_id in pwm_cache:
            continue
        pattern = re.compile(rf"^smartcloudage_{re.escape(device_id)}_pwm(\d+)_light$")
        known = sorted(
            int(m.group(1))
            for ent in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
            if (m := pattern.match(ent.unique_id or ""))
        )
        if known:
            pwm_cache[device_id] = {"ch": [{"ch": number, "mode": "dimmer"} for number in known]}
    # Output that left dimmer mode (state read from the board, not rebuilt from the registry):
    # drop its light and conflict sensor instead of leaving them unavailable for ever.
    for device in devices:
        device_id = device.get("device_id")
        for ch in pwm_channels(pwm_cache.get(device_id)):
            if ch.get("mode") == "dimmer" or "gpio" not in ch:
                continue
            for key, domain in (("light", "light"), ("conflict", "binary_sensor")):
                unique_id = f"smartcloudage_{device_id}_pwm{ch['ch']}_{key}"
                if entity_id := entity_registry.async_get_entity_id(domain, DOMAIN, unique_id):
                    entity_registry.async_remove(entity_id)
    pwm = {}
    for device in devices:
        device_id = device.get("device_id")
        if device_id not in pwm_cache or not pwm_dimmer_channels(pwm_cache[device_id]):
            continue
        controller = PwmController(hass, device_id, device.get("alias") or device_id, device.get("signature"))
        controller.state = pwm_cache[device_id]
        controller.cache = pwm_cache
        # Output switched to or from dimmer mode (here or in the SCA Command): rebuild the entities.
        controller.on_layout_change = lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
        await controller.async_start()
        controller.start_polling()
        hass.async_create_task(controller.async_refresh())
        pwm[device_id] = controller
    hass.data[DOMAIN][entry.entry_id]["pwm"] = pwm
    pwm_rest = [device for device in devices if device.get("device_id") and device.get("device_id") not in pwm]
    silent = [device for device in devices if device.get("device_id") and device.get("device_id") not in cache]

    # The controller device must exist before the platforms load: the A/Cs, TVs and
    # windows link to it (via_device) when added, whatever platform finishes first.
    registry = dr.async_get(hass)
    for device in devices:
        device_id = device.get("device_id")
        if not device_id:
            continue
        alias = device.get("alias") or device_id
        registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            name=f"SmartCloudAge {alias}",
            manufacturer="SmartCloudAge",
            model="MQTT Controller",
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    ## @brief Publishes the current date and time to every configured controller.
    #  @param _now Timestamp supplied by Home Assistant's interval tracker.
    async def send_datetime_to_devices(_now):
        for device in devices:
            device_id = device.get("device_id")
            if not device_id:
                continue
            signature = device.get("signature", device_id)
            await mqtt.async_publish(
                hass,
                f"CloudAge/{device_id}",
                json.dumps(build_datetime_payload(device_id, signature)),
                0,
                False,
            )

    entry.async_on_unload(
        async_track_time_interval(
            hass,
            send_datetime_to_devices,
            timedelta(minutes=SYNC_RTC_INTERVAL),
        )
    )
    hass.async_create_task(send_datetime_to_devices(None))

    ## @brief Asks the controllers without demand entities; reloads when one has demand control.
    async def probe_demand(_now=None):
        nonlocal silent
        if not silent:
            return
        found, silent = await async_probe(hass, silent)
        for controller in found.values():
            cache[controller.device_id] = controller.state
            controller.async_stop()
        if found:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    ## @brief Asks the controllers without dimmer lights; reloads when one got a dimmer output.
    async def probe_pwm(_now=None):
        nonlocal pwm_rest
        if not pwm_rest:
            return
        found, pwm_rest = await async_probe_pwm(hass, pwm_rest)
        for controller in found.values():
            pwm_cache[controller.device_id] = controller.state
        if found:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_create_background_task(hass, probe_pwm(), "smartcloudage pwm probe")
    entry.async_on_unload(async_track_time_interval(hass, probe_pwm, REPROBE_INTERVAL))
    entry.async_create_background_task(hass, probe_demand(), "smartcloudage demand probe")
    entry.async_on_unload(async_track_time_interval(hass, probe_demand, REPROBE_INTERVAL))
    return True


## @brief Unloads all platforms associated with a configuration entry.
#  @param hass Active Home Assistant instance.
#  @param entry SmartCloudAge configuration entry being unloaded.
#  @return Whether every forwarded platform was successfully unloaded.
async def async_unload_entry(hass, entry):
    """Unload a SmartCloudAge config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        data = hass.data.get(DOMAIN, {}).pop(entry.entry_id, {})
        for sender in data.get("ir_senders", {}).values():
            sender.async_stop()
        for controller in data.get("demand", {}).values():
            controller.async_stop()
        for controller in data.get("pwm", {}).values():
            controller.async_stop()
    return unloaded


## @brief Reloads a configuration entry after its options change.
#  @param hass Active Home Assistant instance.
#  @param entry Updated SmartCloudAge configuration entry.
async def _async_reload_entry(hass, entry):
    """Reload entities after an options change."""
    await hass.config_entries.async_reload(entry.entry_id)
