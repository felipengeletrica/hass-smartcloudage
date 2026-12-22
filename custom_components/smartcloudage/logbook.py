"""Logbook entries of the SmartCloudAge events."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import Event, HomeAssistant, callback

from . import input_event
from .schedule import EVENT_SCHEDULE, describe

DOMAIN = "smartcloudage"


## @brief Describes the schedules that fired and the input gestures in the logbook.
@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, str]]], None],
) -> None:
    """Describe the schedule event."""

    @callback
    def describe_schedule(event: Event) -> dict[str, str]:
        return {
            "name": f"SmartCloudAge {event.data['controller']}",
            "message": describe(event.data, hass.config.language),
        }

    async_describe_event(DOMAIN, EVENT_SCHEDULE, describe_schedule)

    @callback
    def describe_input(event: Event) -> dict[str, str]:
        return {
            "name": f"SmartCloudAge {event.data['controller']}",
            "message": input_event.describe(event.data, hass.config.language),
        }

    async_describe_event(DOMAIN, input_event.EVENT_INPUT, describe_input)
