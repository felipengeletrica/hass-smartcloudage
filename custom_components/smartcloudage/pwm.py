"""PWM dimmer of each SmartCloudAge controller (firmware 2.0.19j, command 38).

One @ref PwmController per controller: it reads the state every @ref POLL_INTERVAL, applies every
command-38 answer seen on the broker (also the SCA Command's) and tells its entities. Each output in
dimmer mode becomes a light; a change of the dimmer outputs reloads the entry.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import json
import logging

from homeassistant.components import mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval

from . import pwm_protocol as pp

_LOGGER = logging.getLogger(__name__)

DOMAIN = "smartcloudage"
POLL_INTERVAL = timedelta(seconds=30)
REQUEST_TIMEOUT_S = 5
MISSES_UNTIL_UNAVAILABLE = 3
## Key in hass.data[DOMAIN]: last dimmer state of each controller that has one, by device_id.
PWM_CACHE = "_pwm_cache"


class PwmController:
    """Dimmer state of one SmartCloudAge controller."""

    def __init__(self, hass: HomeAssistant, device_id: str, alias: str, signature: str | None = None) -> None:
        self.hass = hass
        self.device_id = device_id
        self.alias = alias
        self.signature = signature or device_id
        self.state: dict | None = None
        self.available = False
        ## Error of the last refused WRITE ("ir_owned", "not_dimmer"...), "" when none.
        self.last_error = ""
        self._misses = 0
        self._layout: tuple | None = None
        self._lock = asyncio.Lock()
        self._pending: asyncio.Future | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: list[Callable[[], None]] = []
        self._subscribed = False
        self.on_layout_change: Callable[[], None] | None = None
        self.cache: dict | None = None

    @property
    def unique_prefix(self) -> str:
        return f"smartcloudage_{self.device_id}_pwm"

    @property
    def device_info(self) -> dict:
        return {"identifiers": {(DOMAIN, self.device_id)}}

    def channel(self, number: int) -> dict | None:
        return pp.channel(self.state, number)

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def async_start(self) -> bool:
        if not self._subscribed:
            try:
                self._unsubscribe.append(
                    await mqtt.async_subscribe(self.hass, f"+/{self.device_id}/#", self._message_received, 0)
                )
                self._subscribed = True
            except HomeAssistantError as err:
                _LOGGER.debug("SmartCloudAge %s: brilho PWM sem MQTT (%s)", self.alias, err)
                return False
        return True

    def start_polling(self) -> None:
        self._unsubscribe.append(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL))

    def async_stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        self._subscribed = False

    async def _async_poll(self, _now) -> None:
        await self.async_refresh()

    async def _async_request(self, command_type: int, payload: dict) -> dict | None:
        async with self._lock:
            self._pending = self.hass.loop.create_future()
            message = pp.build_command(self.device_id, command_type, payload, self.signature)
            try:
                await mqtt.async_publish(self.hass, f"CloudAge/{self.device_id}", json.dumps(message), 0, False)
            except HomeAssistantError as err:
                _LOGGER.debug("SmartCloudAge %s: comando 38 não enviado (%s)", self.alias, err)
                return None
            try:
                return await asyncio.wait_for(self._pending, REQUEST_TIMEOUT_S)
            except TimeoutError:
                return None
            finally:
                self._pending = None

    async def _message_received(self, msg) -> None:
        raw = msg.payload.decode("utf-8", "replace") if isinstance(msg.payload, bytes) else str(msg.payload)
        state = pp.parse_response(raw)
        if state is None:
            return
        self._apply(state)
        if self._pending is not None and not self._pending.done():
            self._pending.set_result(state)

    @callback
    def _apply(self, state: dict) -> None:
        self.state = state
        self.available = True
        self._misses = 0
        layout = tuple(pp.dimmer_channels(state))
        if self._layout is None and self.cache is not None and self.device_id in self.cache:
            self._layout = tuple(pp.dimmer_channels(self.cache[self.device_id]))
        changed = self._layout is not None and layout != self._layout
        if self.cache is not None:
            self.cache[self.device_id] = state
        self._layout = layout
        self._notify()
        if changed and self.on_layout_change is not None:
            self.on_layout_change()

    async def async_refresh(self) -> bool:
        """Reads the state now (command 38 READ). Subscribes first if MQTT was not ready at setup."""
        if not await self.async_start():
            return False
        if await self._async_request(pp.READ, {}) is None:
            self._misses += 1
            if self.available and self._misses >= MISSES_UNTIL_UNAVAILABLE:
                self.available = False
                self._notify()
            return False
        return True

    async def async_write(self, payload: dict) -> bool:
        """Sends a WRITE; False (and a warning with the board's code) when refused or lost."""
        state = await self._async_request(pp.WRITE, payload)
        if state is None:
            _LOGGER.warning("SmartCloudAge %s: brilho PWM sem resposta", self.alias)
            return False
        self.last_error = "" if state.get("ok", 1) else str(state.get("error") or "?")
        if self.last_error:
            _LOGGER.warning("SmartCloudAge %s: brilho PWM recusado (%s)", self.alias, self.last_error)
            self._notify()
            return False
        # The answer comes at the start of a fade: read again when it ends, so "now" is right.
        fade = int(payload.get("fade_ms") or 0)
        if fade > 0:
            async def _after_fade() -> None:
                await asyncio.sleep(fade / 1000 + 0.3)
                await self.async_refresh()

            self.hass.async_create_background_task(_after_fade(), f"smartcloudage pwm fade {self.device_id}")
        return True


async def async_probe(hass: HomeAssistant, devices: list[dict]) -> tuple[dict[str, PwmController], list[dict]]:
    """Asks every controller for its dimmer state; keeps those with at least one dimmer output.

    @return (controllers by device_id, devices without dimmer outputs or that did not answer).
    """
    candidates = []
    rest: list[dict] = []
    for device in devices:
        device_id = device.get("device_id")
        if not device_id:
            continue
        controller = PwmController(hass, device_id, device.get("alias") or device_id, device.get("signature"))
        if not await controller.async_start():
            rest.append(device)
            continue
        candidates.append((device, controller))
    results = await asyncio.gather(*(controller.async_refresh() for _, controller in candidates))
    found: dict[str, PwmController] = {}
    for (device, controller), answered in zip(candidates, results):
        controller.async_stop()
        if answered and pp.dimmer_channels(controller.state):
            found[controller.device_id] = controller
        else:
            rest.append(device)
    if found:
        _LOGGER.info("SmartCloudAge: brilho PWM em %s", ", ".join(c.alias for c in found.values()))
    return found, rest


class PwmEntity:
    """Mixin of the dimmer entities: device and updates from the controller."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def _init_pwm(self, controller: PwmController, number: int, key: str) -> None:
        self.controller = controller
        self.number = number
        self._attr_unique_id = f"{controller.unique_prefix}{number}_{key}"
        self._attr_device_info = controller.device_info
        self._attr_translation_placeholders = {"channel": str(number)}

    @property
    def ch(self) -> dict | None:
        return self.controller.channel(self.number)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.controller.add_listener(self.async_write_ha_state))
