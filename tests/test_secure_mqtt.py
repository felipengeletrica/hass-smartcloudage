"""Tests for the encrypted MQTT messages (firmware 2.0.26a+)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

from homeassistant.components.mqtt.models import ReceiveMessage
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartcloudage import envelope, secure_mqtt
from custom_components.smartcloudage.envelope import NO_SESSION, RESYNC, Channel, State, derive, seal, unseal

# Before conftest.py replaces the publish of the integration.
async_publish = secure_mqtt.async_publish
KEY = "ABCD-EFGH-JKLM-NPQR-STUV-WXYZ"
OTHER = "WXYZ-ABCD-EFGH-JKLM-NPQR-STUV"
CMD = "CloudAge/dev"
OUT = "CloudAge/dev/OutTopic/"
# test/envelope_host/vectors.inc of the firmware, V_COMMAND.
VECTOR = bytes.fromhex("5343453101020304050607080000000700000001a0a1a2a3a4a5a6a7a8a9aaabb57d7b5b5dd8b79565bb215dac91718b0687629737c0d035fa2c30d639ff14c79f7b5e188237d2")


class Board:
    """What the firmware does with the envelopes (src/MQTT/envelope.h)."""

    def __init__(self, text=KEY, session=b"S" * 8):
        self.key, self.session, self.counter = derive(text), session, 0
        self.last, self.ran = {}, []

    def say(self, plain: bytes) -> bytes:
        self.counter += 1
        return seal(self.key, self.session, 0, self.counter, OUT, plain)

    def reboot(self, session=b"T" * 8):
        self.session, self.counter, self.last = session, 0, {}

    def command(self, payload: bytes) -> bytes | None:
        opened = unseal(self.key, CMD, payload)
        if opened is None:
            return None
        session, sender, counter, plain = opened
        if session != self.session:
            return self.say(RESYNC)
        if counter <= self.last.get(sender, 0):
            return None
        self.last[sender] = counter
        self.ran.append(plain)
        number = json.loads(plain)["command"]
        return self.say(b'{"response":{"type":3,"command":%d,"status":1}}' % number)


def cmd(number: int) -> bytes:
    return b'{"command":%d,"type":1}' % number


def test_vector_of_the_firmware():
    """The same bytes the C code of the board is tested with."""
    nonce = bytes(range(0xA0, 0xAC))
    with patch.object(envelope.os, "urandom", return_value=nonce):
        sealed = seal(derive(KEY), bytes(range(1, 9)), 7, 1, CMD, b'{"command":18,"type":2}')
    assert sealed == VECTOR
    assert unseal(derive(KEY), CMD, VECTOR) == (bytes(range(1, 9)), 7, 1, b'{"command":18,"type":2}')
    assert unseal(derive(KEY), "CloudAge/other", VECTOR) is None
    assert unseal(derive(OTHER), CMD, VECTOR) is None


@pytest.mark.parametrize(
    ("text", "valid"),
    [(KEY, True), ("a" * 16, True), ("a" * 64, True), ("a" * 15, False), ("a" * 65, False),
     ("a b" * 6, False), ("ç" * 16, False)],
)
def test_key_rule(text, valid):
    assert envelope.key_text_valid(text) is valid


def test_command_after_reboot_is_sent_again_once():
    board, channel = Board(), Channel(KEY)
    # Answered before the new session: it ran, it is not sent again.
    channel.incoming(OUT, board.say(b"{}"))
    channel.incoming(OUT, board.command(channel.outgoing(CMD, cmd(11))))
    board.reboot()
    answers = [board.command(channel.outgoing(CMD, cmd(n))) for n in (12, 13)]
    assert board.ran == [cmd(11)]
    assert channel.incoming(OUT, answers[0]) == RESYNC
    for again in channel.resend(CMD):
        board.command(again)
    assert board.ran == [cmd(11), cmd(12), cmd(13)]
    assert channel.resend(CMD) == []


def test_first_command_without_a_session():
    board, channel = Board(), Channel(KEY)
    first = channel.outgoing(CMD, cmd(18))
    assert first[4:12] == NO_SESSION
    assert channel.incoming(OUT, board.command(first)) == RESYNC
    for again in channel.resend(CMD):
        board.command(again)
    assert board.ran == [cmd(18)]


def test_repeated_messages_are_refused():
    board, channel = Board(), Channel(KEY)
    old = board.say(b"old")
    assert channel.incoming(OUT, old) == b"old"
    assert channel.incoming(OUT, board.say(b"")) == b""
    # The other subscriptions of Home Assistant get the same object.
    assert channel.incoming(OUT, old) == b"old"
    assert channel.incoming(OUT, bytes(bytearray(old))) is None
    board.reboot()
    assert channel.incoming(OUT, board.say(b"new")) == b"new"
    assert channel.incoming(OUT, bytes(bytearray(old))) is None
    # A command (sender other than the board) is not accepted as a reply.
    assert channel.incoming(OUT, seal(derive(KEY), board.session, 7, 99, OUT, b"x")) is None


def test_states():
    board = Board()
    assert Channel().incoming(OUT, b"{}") == b"{}"
    for channel, payload, state in (
        (Channel(), board.say(b"{}"), State.KEY_MISSING),
        (Channel(OTHER), board.say(b"{}"), State.KEY_WRONG),
        (Channel(KEY), b"{}", State.NOT_ENCRYPTED),
    ):
        assert channel.incoming(OUT, payload) is None
        assert channel.state is state


def _message(payload, topic=OUT):
    return ReceiveMessage(topic, payload, 0, False, "CloudAge/dev/OutTopic/#", dt_util.utcnow().timestamp())


@pytest.fixture
def broker():
    """The MQTT integration, replaced."""
    with patch.object(secure_mqtt.ha_mqtt, "async_publish", new_callable=AsyncMock) as publish, patch.object(
        secure_mqtt.ha_mqtt, "async_subscribe", new_callable=AsyncMock
    ) as subscribe:
        yield publish, subscribe


async def _subscribe(hass, broker, msg_callback):
    await secure_mqtt.async_subscribe(hass, "CloudAge/dev/OutTopic/#", msg_callback, 0)
    assert broker[1].call_args.kwargs == {"encoding": None}
    return broker[1].call_args.args[2]


async def test_without_a_key_nothing_changes(hass, broker):
    got = []
    receive = await _subscribe(hass, broker, callback(lambda msg: got.append(msg.payload)))
    receive(_message('{"a":"ç"}'.encode()))
    receive(_message(b"\xff\xfe"))
    assert got == ['{"a":"ç"}']
    await async_publish(hass, CMD, '{"command":18}', 0, False)
    broker[0].assert_awaited_once_with(hass, CMD, '{"command":18}', 0, False)


async def test_sync_and_async_callbacks_get_open_messages_in_order(hass, broker):
    secure_mqtt.set_keys(hass, [{"device_id": "dev", "mqtt_key": KEY}])
    sync, later = [], []

    async def on_message(msg):
        later.append(msg.payload)

    first = await _subscribe(hass, broker, callback(lambda msg: sync.append(msg.payload)))
    second = await _subscribe(hass, broker, on_message)
    board = Board()
    for body in (b"1", b"2", b"3"):
        message = _message(board.say(body))
        second(message)
        first(message)
    await hass.async_block_till_done()
    assert sync == later == ["1", "2", "3"]


async def test_resync_sends_the_command_again(hass, broker):
    secure_mqtt.set_keys(hass, [{"device_id": "dev", "mqtt_key": KEY}])
    got = []
    receive = await _subscribe(hass, broker, callback(lambda msg: got.append(msg.payload)))
    board = Board()
    await async_publish(hass, CMD, '{"command":11}', 0, False)
    sent = broker[0].call_args.args[2]
    assert b"command" not in sent
    answer = _message(board.command(sent))
    receive(answer)
    receive(answer)
    await hass.async_block_till_done()
    assert broker[0].await_count == 2
    board.command(broker[0].call_args.args[2])
    assert board.ran == [b'{"command":11}']
    assert got == []


async def test_reload_keeps_the_session_and_a_new_key_does_not(hass):
    devices = [{"device_id": "dev", "mqtt_key": KEY}]
    secure_mqtt.set_keys(hass, devices)
    before = secure_mqtt._channel(hass, "dev")
    secure_mqtt.set_keys(hass, devices)
    assert secure_mqtt._channel(hass, "dev") is before
    secure_mqtt.set_keys(hass, [{"device_id": "dev"}])
    assert secure_mqtt._channel(hass, "dev").text is None


async def test_repairs_issue_appears_and_goes(hass, broker):
    MockConfigEntry(domain="smartcloudage", data={"devices": [{"device_id": "dev", "alias": "Bancada"}]}).add_to_hass(hass)
    receive = await _subscribe(hass, broker, callback(lambda msg: None))
    board, registry = Board(), ir.async_get(hass)
    receive(_message(board.say(b"{}")))
    issue = registry.async_get_issue("smartcloudage", "mqtt_key_dev")
    assert issue.translation_key == "key_missing"
    assert issue.translation_placeholders == {"controller": "Bancada"}
    secure_mqtt.set_keys(hass, [{"device_id": "dev", "mqtt_key": OTHER}])
    assert registry.async_get_issue("smartcloudage", "mqtt_key_dev") is None
    receive(_message(board.say(b"{}")))
    assert registry.async_get_issue("smartcloudage", "mqtt_key_dev").translation_key == "key_wrong"
    secure_mqtt.set_keys(hass, [{"device_id": "dev", "mqtt_key": KEY}])
    receive(_message(b"{}"))
    assert registry.async_get_issue("smartcloudage", "mqtt_key_dev").translation_key == "not_encrypted"
    receive(_message(board.say(b"{}")))
    assert registry.async_get_issue("smartcloudage", "mqtt_key_dev") is None


async def _key_step(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "mqtt_key"})


async def test_options_save_and_remove_the_key(hass, device_config):
    entry = MockConfigEntry(domain="smartcloudage", data={"devices": [device_config]})
    entry.add_to_hass(hass)
    result = await _key_step(hass, entry)
    assert "remove_key" not in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"mqtt_key": "curta"})
    assert result["errors"] == {"mqtt_key": "mqtt_key_invalid"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"mqtt_key": f" {KEY} "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["devices"][0]["mqtt_key"] == KEY

    # Another option saved later keeps it; the form never shows it.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    await hass.async_block_till_done()
    assert entry.options["devices"][0]["mqtt_key"] == KEY
    result = await _key_step(hass, entry)
    assert KEY not in str(result)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"remove_key": True})
    assert "mqtt_key" not in entry.options["devices"][0]
    assert entry.options["devices"][0]["meters"] == device_config["meters"]


def test_texts_of_every_language():
    from pathlib import Path

    base = Path(secure_mqtt.__file__).parent
    for name in ("strings.json", "translations/pt-BR.json", "translations/en.json"):
        texts = json.loads((base / name).read_text(encoding="utf-8"))
        assert {"key_missing", "key_wrong", "not_encrypted"} <= set(texts["issues"])
        assert "mqtt_key" in texts["options"]["step"]["init"]["menu_options"]
        assert "mqtt_key_invalid" in texts["options"]["error"]
