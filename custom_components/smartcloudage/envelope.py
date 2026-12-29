"""Encrypted messages of the controller (firmware 2.0.26a+), without Home Assistant.

Format in PROTOCOL.md of the firmware, "Encrypted messages":
"SCE1" | session 8 | sender 4 | counter 4 | nonce 12 | AES-256-GCM | tag 16
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import os
import re
import struct
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"SCE1"
HEADER = 32
TAG = 16
NO_SESSION = bytes(8)
KEY_MIN = 16
KEY_MAX = 64
RESYNC = b'{"mqtt_key":"resync"}'
_COMMAND = re.compile(rb'"command"\s*:\s*(\d+)')
_REPLY = re.compile(rb'"type"\s*:\s*3\s*,\s*"command"\s*:\s*(\d+)')
## Seconds a command waits for the board to say that its session was old.
RESEND_S = 3.0


## @brief 16 to 64 visible ASCII characters, no spaces: the rule of the board.
def key_text_valid(text: str) -> bool:
    return KEY_MIN <= len(text) <= KEY_MAX and all("!" <= c <= "~" for c in text)


## @brief AES key of the text shown in the portal of the board or in the SCA.
def derive(text: str) -> bytes:
    return hashlib.sha256(b"SmartCloudAge MQTT key v1:" + text.encode("ascii")).digest()


def is_envelope(payload: bytes) -> bool:
    # Equal: an empty message, a read that found nothing.
    return len(payload) >= HEADER + TAG and payload.startswith(MAGIC)


def seal(key: bytes, session: bytes, sender: int, counter: int, topic: str, plain: bytes) -> bytes:
    nonce = os.urandom(12)
    header = MAGIC + session + struct.pack(">II", sender, counter) + nonce
    return header + AESGCM(key).encrypt(nonce, plain, header + topic.encode())


## @brief Opens an envelope.
#  @return (session, sender, counter, plain), or None: other key or changed message.
def unseal(key: bytes, topic: str, payload: bytes) -> tuple[bytes, int, int, bytes] | None:
    if not is_envelope(payload):
        return None
    header, body = payload[:HEADER], payload[HEADER:]
    try:
        plain = AESGCM(key).decrypt(header[20:], body, header + topic.encode())
    except InvalidTag:
        return None
    return header[4:12], *struct.unpack(">II", header[12:20]), plain


class State(Enum):
    """What is known about the messages of a controller."""

    UNKNOWN = "unknown"
    OK = "ok"
    KEY_MISSING = "key_missing"  # encrypted, no key here
    KEY_WRONG = "key_wrong"  # encrypted with another key
    NOT_ENCRYPTED = "not_encrypted"  # key here, plain messages: ignored


@dataclass
class _Sent:
    body: bytes
    session: bytes
    at: float


@dataclass
class Channel:
    """Key and session of one controller."""

    text: str | None = None
    state: State = State.UNKNOWN
    _key: bytes | None = None
    _session: bytes = NO_SESSION
    _last: int = 0
    _old: deque = field(default_factory=lambda: deque(maxlen=64))
    _sender: int = field(default_factory=lambda: int.from_bytes(os.urandom(4), "big") or 1)
    _counter: int = 0
    _sent: list[_Sent] = field(default_factory=list)
    _seen: deque = field(default_factory=lambda: deque(maxlen=16))

    def __post_init__(self) -> None:
        self._key = derive(self.text) if self.text else None

    ## @brief Command ready to publish: plain without a key.
    def outgoing(self, topic: str, body: bytes) -> bytes:
        if self._key is None:
            return body
        now = time.monotonic()
        self._sent = [sent for sent in self._sent if now - sent.at < RESEND_S]
        self._sent.append(_Sent(body, self._session, now))
        return self._seal(topic, body)

    def _seal(self, topic: str, body: bytes) -> bytes:
        self._counter += 1
        return seal(self._key, self._session, self._sender, self._counter, topic, body)

    ## @brief Opens a message of the board.
    #  @return JSON bytes, or None when it must be ignored.
    def incoming(self, topic: str, payload: bytes) -> bytes | None:
        # Home Assistant hands the same object to each subscription of the integration;
        # a copy that arrives again from the broker is another object and is refused below.
        for seen, plain in self._seen:
            if seen is payload:
                return plain
        if not is_envelope(payload):
            if self._key is None:
                self.state = State.OK
                return payload
            self.state = State.NOT_ENCRYPTED
            return None
        if self._key is None:
            self.state = State.KEY_MISSING
            return None
        opened = unseal(self._key, topic, payload)
        if opened is None:
            self.state = State.KEY_WRONG
            return None
        session, sender, counter, plain = opened
        # Repeated by somebody: of an earlier session, or already seen in this one.
        if sender != 0 or session in self._old or (session == self._session and counter <= self._last):
            return None
        if session != self._session:
            if self._session != NO_SESSION:
                self._old.append(self._session)
            self._session = session
        self._last = counter
        self.state = State.OK
        self._answered(plain)
        self._seen.append((payload, plain))
        return plain

    ## @brief A command the board answered did run: never send it again.
    def _answered(self, plain: bytes) -> None:
        if (reply := _REPLY.search(plain)) is None:
            return
        for sent in self._sent:
            command = _COMMAND.search(sent.body)
            if command and command[1] == reply[1]:
                self._sent.remove(sent)
                return

    ## @brief Commands to send again: the board did not run them, their session was old.
    def resend(self, topic: str) -> list[bytes]:
        now = time.monotonic()
        rejected = [s for s in self._sent if s.session != self._session and now - s.at < RESEND_S]
        self._sent = []  # only once each
        return [self._seal(topic, sent.body) for sent in rejected]
