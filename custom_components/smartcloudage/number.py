"""Demand limit of the SmartCloudAge demand controller (fixed-limit configurations only)."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfPower

from . import demand_protocol as dp
from .demand import DOMAIN, DemandEntity


async def async_setup_entry(hass, entry, async_add_entities):
    """Create the limit of each controller that uses a fixed limit (Blue/Green tariffs use contracts)."""
    demand = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("demand", {})
    async_add_entities(
        DemandLimitNumber(controller) for controller in demand.values() if dp.is_fixed_limit(controller.config)
    )


class DemandLimitNumber(DemandEntity, NumberEntity):
    """Fixed demand limit (kW): the controller keeps the window average below it."""

    _attr_translation_key = "demand_limit_setting"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_native_min_value = 0.1
    _attr_native_max_value = 1000
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(self, controller) -> None:
        self._init_demand(controller, "limit_setting")

    @property
    def native_value(self):
        limit = (self.controller.config or {}).get("limit_w")
        return round(float(limit) / 1000, 1) if isinstance(limit, (int, float)) and limit > 0 else None

    async def async_set_native_value(self, value: float) -> None:
        await self.controller.async_set_limit(round(value * 1000))
