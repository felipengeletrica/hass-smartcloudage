"""Logbook entries of the SmartCloudAge events."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import Event, HomeAssistant, callback

from .schedule import EVENT_SCHEDULE, describe

DOMAIN = "smartcloudage"


## @brief Describes the schedules that fired in the logbook.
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
