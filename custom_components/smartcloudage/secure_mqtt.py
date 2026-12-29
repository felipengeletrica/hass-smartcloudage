"""MQTT of the integration: encrypts and opens the messages of controllers with a key.

Same async_publish / async_subscribe as the MQTT integration, which every module uses
through this one. Without a key nothing changes for them.
"""

from __future__ import annotations

from dataclasses import replace
import inspect
import logging

from homeassistant.components import mqtt as ha_mqtt
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .envelope import RESYNC, Channel, State, is_envelope

DOMAIN = "smartcloudage"
_CHANNELS = "smartcloudage_mqtt_channels"
_LOGGER = logging.getLogger(__name__)


def _channel(hass: HomeAssistant, device_id: str) -> Channel:
    return hass.data.setdefault(_CHANNELS, {}).setdefault(device_id, Channel())


## @brief Keys of the controllers of an entry. An unchanged key keeps its session on reload.
def set_keys(hass: HomeAssistant, devices: list[dict]) -> None:
    channels = hass.data.setdefault(_CHANNELS, {})
    for device in devices:
        device_id = device.get("device_id")
        text = device.get("mqtt_key") or None
        if device_id and _channel(hass, device_id).text != text:
            channels[device_id] = Channel(text)
            ir.async_delete_issue(hass, DOMAIN, _issue(device_id))


def _issue(device_id: str) -> str:
    return f"mqtt_key_{device_id}"


## @brief Shows in Repairs why the messages of a controller cannot be used.
def _report(hass: HomeAssistant, device_id: str, state: State) -> None:
    if state in (State.OK, State.UNKNOWN):
        ir.async_delete_issue(hass, DOMAIN, _issue(device_id))
        return
    _LOGGER.warning("SmartCloudAge %s: messages ignored (%s)", device_id, state.value)
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue(device_id),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=state.value,
        translation_placeholders={"controller": _name(hass, device_id)},
    )


def _name(hass: HomeAssistant, device_id: str) -> str:
    for entry in hass.config_entries.async_entries(DOMAIN):
        for device in entry.options.get("devices", entry.data.get("devices", [])):
            if device.get("device_id") == device_id:
                return device.get("alias") or device_id
    return device_id


async def async_publish(hass, topic, payload, qos=0, retain=False) -> None:
    """Publish a command to a controller, encrypted when it has a key."""
    body = payload.encode() if isinstance(payload, str) else payload
    sealed = _channel(hass, topic.split("/")[1]).outgoing(topic, body)
    # The plain path is the one it always was.
    await ha_mqtt.async_publish(hass, topic, payload if sealed is body else sealed, qos, retain)


async def async_subscribe(hass, topic, msg_callback, qos=0):
    """Subscribe to a controller; the callback only gets open messages, as text."""

    @callback
    def open_message(msg):
        raw = msg.payload if isinstance(msg.payload, bytes) else str(msg.payload).encode()
        parts = msg.topic.split("/")
        if len(parts) < 2:
            return None
        if len(parts) < 3:
            # Commands (ours or of other programs), seen by the "+/<id>/#" subscriptions.
            plain = None if is_envelope(raw) else raw
        else:
            channel = _channel(hass, parts[1])
            before = channel.state
            plain = channel.incoming(msg.topic, raw)
            if channel.state is not before:
                _report(hass, parts[1], channel.state)
            if plain == RESYNC:
                for command in channel.resend(f"{parts[0]}/{parts[1]}"):
                    hass.async_create_task(ha_mqtt.async_publish(hass, f"{parts[0]}/{parts[1]}", command, 0, False))
                return None
        if plain is None:
            return None
        try:
            return replace(msg, payload=plain.decode("utf-8"))
        except UnicodeDecodeError:
            _LOGGER.debug("SmartCloudAge: message that is not text on %s", msg.topic)
            return None

    is_coroutine = inspect.iscoroutinefunction(msg_callback)

    # Opened here and now, never inside a task: counters only go up in the order of arrival.
    @callback
    def received(msg) -> None:
        if (message := open_message(msg)) is None:
            return
        if is_coroutine:
            hass.async_create_task(msg_callback(message))
        else:
            msg_callback(message)

    return await ha_mqtt.async_subscribe(hass, topic, received, qos, encoding=None)
