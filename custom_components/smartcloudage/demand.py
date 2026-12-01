"""Demand controller of each SmartCloudAge controller (firmware 2.0.15a+, command 35).

One @ref DemandController per controller: it reads the state every @ref POLL_INTERVAL, applies every
command-35 answer and DEMAND_STATUS message seen on the broker (also the SCA Command's) and tells its
entities. Controllers are detected at setup: only those that answer with at least one load get entities.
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

from . import demand_protocol as dp
from .window import outputs_from_message

_LOGGER = logging.getLogger(__name__)

DOMAIN = "smartcloudage"
POLL_INTERVAL = timedelta(seconds=15)
REPROBE_INTERVAL = timedelta(minutes=5)
REQUEST_TIMEOUT_S = 6
MISSES_UNTIL_UNAVAILABLE = 3
## Event fired on every controller action (shed, restore, override, start...).
EVENT_DEMAND = "smartcloudage_demand"
## Key in hass.data[DOMAIN]: last state of each controller with demand control, by device_id.
DEMAND_CACHE = "_demand_cache"


class DemandController:
    """State of the demand controller of one SmartCloudAge controller."""

    def __init__(self, hass: HomeAssistant, device_id: str, alias: str, signature: str | None = None) -> None:
        self.hass = hass
        self.device_id = device_id
        self.alias = alias
        self.signature = signature or device_id
        self.state: dict | None = None
        self.outputs: int | None = None
        self.available = False
        self._misses = 0
        self._layout: tuple | None = None
        self._lock = asyncio.Lock()
        self._pending: asyncio.Future | None = None
        self._pending_kind: str | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsubscribe: list[Callable[[], None]] = []
        ## Called when the loads change (added, removed, renamed): the entities must be rebuilt.
        self.on_layout_change: Callable[[], None] | None = None
        ## Shared cache of the last states (kept across reloads of the entry).
        self.cache: dict | None = None

    # ------------------------------------------------------------------ identity
    @property
    def unique_prefix(self) -> str:
        return f"smartcloudage_{self.device_id}_demand"

    @property
    def device_info(self) -> dict:
        return {"identifiers": {(DOMAIN, self.device_id)}}

    @property
    def config(self) -> dict | None:
        config = (self.state or {}).get("config")
        return config if isinstance(config, dict) else None

    def loads(self) -> list[dict]:
        return dp.loads(self.state)

    # ------------------------------------------------------------------ listeners
    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    # ------------------------------------------------------------------ MQTT
    async def async_start(self) -> bool:
        """Listens to the controller. False when MQTT is not ready."""
        if not self._unsubscribe:
            try:
                self._unsubscribe.append(
                    await mqtt.async_subscribe(self.hass, f"+/{self.device_id}/#", self._message_received, 0)
                )
            except HomeAssistantError as err:
                _LOGGER.debug("SmartCloudAge %s: demanda sem MQTT (%s)", self.alias, err)
                return False
        return True

    def start_polling(self) -> None:
        self._unsubscribe.append(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL))

    def async_stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()

    async def _async_poll(self, _now) -> None:
        await self.async_refresh()

    async def _async_request(self, command_type: int, payload: dict) -> str | None:
        async with self._lock:
            self._pending = self.hass.loop.create_future()
            self._pending_kind = "read" if command_type == dp.READ else "write"
            message = dp.build_command(self.device_id, command_type, payload, self.signature)
            try:
                await mqtt.async_publish(self.hass, f"CloudAge/{self.device_id}", json.dumps(message), 0, False)
            except HomeAssistantError as err:
                _LOGGER.debug("SmartCloudAge %s: comando 35 não enviado (%s)", self.alias, err)
                return None
            try:
                return await asyncio.wait_for(self._pending, REQUEST_TIMEOUT_S)
            except TimeoutError:
                return None
            finally:
                self._pending = None
                self._pending_kind = None

    async def _message_received(self, msg) -> None:
        raw = msg.payload.decode("utf-8", "replace") if isinstance(msg.payload, bytes) else str(msg.payload)
        if dp.is_demand_response(raw):
            state = dp.parse_demand_response(raw)
            if state is not None:
                self._apply(state)  # also the answers to the SCA Command
            if self._pending is not None and not self._pending.done():
                if (self._pending_kind == "read" and state is not None) or (
                    self._pending_kind == "write" and dp.parse_write_response(raw) is not None
                ):
                    self._pending.set_result(raw)
            return
        state, event, out = dp.parse_demand_event(raw)
        if state is not None:
            self._apply(state)
            label = next((dp.load_label(load) for load in self.loads() if int(load["out"]) == out), None)
            self.hass.bus.async_fire(
                EVENT_DEMAND,
                {"device_id": self.device_id, "controller": self.alias, "event": event, "out": out, "load": label},
            )
            return
        outputs = outputs_from_message(raw)
        if outputs is not None and outputs != self.outputs:
            self.outputs = outputs
            self._notify()

    @callback
    def _apply(self, state: dict) -> None:
        self.state = state
        self.available = True
        self._misses = 0
        layout = tuple((int(load["out"]), dp.load_label(load)) for load in self.loads())
        if self._layout is None and self.cache is not None and self.device_id in self.cache:
            old = self.cache[self.device_id]
            self._layout = tuple((int(load["out"]), dp.load_label(load)) for load in dp.loads(old))
        changed = self._layout is not None and layout != self._layout
        if self.cache is not None:
            self.cache[self.device_id] = state
        self._layout = layout
        self._notify()
        if changed and self.on_layout_change is not None:
            self.on_layout_change()

    # ------------------------------------------------------------------ commands
    async def async_refresh(self) -> bool:
        """Reads the state now (command 35 READ)."""
        raw = await self._async_request(dp.READ, {})
        if raw is None:
            self._misses += 1
            if self.available and self._misses >= MISSES_UNTIL_UNAVAILABLE:
                self.available = False
                self._notify()
            return False
        return True

    async def _async_write(self, payload: dict) -> bool:
        raw = await self._async_request(dp.WRITE, payload)
        saved = bool(raw is not None and dp.parse_write_response(raw))
        if not saved:
            _LOGGER.warning("SmartCloudAge %s: o controlador recusou a configuração da demanda", self.alias)
        await self.async_refresh()
        return saved

    async def async_set_enabled(self, enabled: bool) -> bool:
        return await self._async_write(dp.enabled_payload(enabled))

    async def async_set_start(self, enabled: bool) -> bool:
        if self.config is None:
            return False
        return await self._async_write(dp.config_payload(dp.with_start(self.config, enabled)))

    async def async_set_limit(self, limit_w: int) -> bool:
        if not dp.is_fixed_limit(self.config):
            return False
        return await self._async_write(dp.config_payload(dp.with_limit(self.config, limit_w)))


async def async_probe(hass: HomeAssistant, devices: list[dict]) -> tuple[dict[str, DemandController], list[dict]]:
    """Asks every controller for its demand state; keeps those with loads configured.

    @return (controllers by device_id, devices that did not answer).
    """
    candidates = []
    silent: list[dict] = []
    for device in devices:
        device_id = device.get("device_id")
        if not device_id:
            continue
        controller = DemandController(hass, device_id, device.get("alias") or device_id, device.get("signature"))
        if not await controller.async_start():
            silent.append(device)
            continue
        candidates.append((device, controller))
    results = await asyncio.gather(*(controller.async_refresh() for _, controller in candidates))
    found: dict[str, DemandController] = {}
    for (device, controller), answered in zip(candidates, results):
        if answered and dp.is_configured(controller.state):
            found[controller.device_id] = controller
            controller.start_polling()
            continue
        controller.async_stop()
        if not answered:
            silent.append(device)
    if found:
        _LOGGER.info("SmartCloudAge: controle de demanda em %s", ", ".join(c.alias for c in found.values()))
    return found, silent


class DemandEntity:
    """Mixin of the demand entities: device, availability and updates from the controller."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def _init_demand(self, controller: DemandController, key: str) -> None:
        self.controller = controller
        self._attr_unique_id = f"{controller.unique_prefix}_{key}"
        self._attr_device_info = controller.device_info

    @property
    def available(self) -> bool:
        return self.controller.available and self.controller.state is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.controller.add_listener(self.async_write_ha_state))
