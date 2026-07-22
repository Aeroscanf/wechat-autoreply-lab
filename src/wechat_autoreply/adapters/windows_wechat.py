"""Guarded Windows desktop WeChat adapter backed by visible UI automation.

The optional ``wxauto4`` backend controls only the visible desktop client. It
does not reverse a private protocol, inject code, or hook a WeChat process.
Desktop layouts and third-party backend compatibility remain volatile, so the
adapter polls exact allowlisted conversations, snapshots them at startup, and
fails closed on every uncertain UI state.
"""

from __future__ import annotations

import hashlib
import logging
import sys
import tempfile
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Protocol

from wechat_autoreply.domain.models import InboundMessage, OutboundMessage

LOGGER = logging.getLogger(__name__)


class WindowsAdapterUnavailable(RuntimeError):
    """Raised when the optional desktop automation backend is unavailable."""


class _WxAuto4Client(Protocol):
    def ChatWith(self, who: str, *, exact: bool = True) -> Any:  # noqa: N802
        ...

    def ChatInfo(self) -> Any:  # noqa: N802
        ...

    def GetAllMessage(self) -> Sequence[Any]:  # noqa: N802
        ...

    def SendMsg(  # noqa: N802
        self,
        *,
        msg: str,
        who: str,
        clear: bool,
        at: Any,
        exact: bool,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class WindowsWeChatSettings:
    """Settings for one validated wxauto4-supported desktop client version."""

    window_title: str = "微信"
    whitelist: tuple[str, ...] = ()
    enable_live_send: bool = False
    tracked_message_limit: int = 600

    def __post_init__(self) -> None:
        if not self.window_title.strip():
            raise ValueError("window_title must not be blank")
        if self.tracked_message_limit < 20:
            raise ValueError("tracked_message_limit must be at least 20")
        if any(not isinstance(chat, str) or not chat.strip() for chat in self.whitelist):
            raise ValueError("whitelist must contain non-blank conversation titles")


class WindowsWeChatAdapter:
    """Read and send text using wxauto4 with strict allowlist checks.

    The first successful poll snapshots visible incoming messages without
    emitting them. This intentionally loses messages that arrived while the
    worker was offline rather than sending a potentially stale auto-reply.
    """

    def __init__(
        self,
        settings: WindowsWeChatSettings | None = None,
        *,
        client: _WxAuto4Client | None = None,
    ) -> None:
        self.settings = settings or WindowsWeChatSettings()
        self._client = client
        self._seen_by_conversation: dict[str, set[str]] = {}
        self._lock = RLock()

    def poll_unread(self) -> Sequence[InboundMessage]:
        """Poll only exact allowlisted chats and return new visible text messages."""

        with self._lock:
            client = self._require_client()
            observed: list[InboundMessage] = []
            for conversation in self.settings.whitelist:
                if not self._open_exact_chat(client, conversation):
                    continue
                current = self._incoming_visible_messages(client, conversation)
                known = self._seen_by_conversation.get(conversation)
                current_fingerprints = {fingerprint for fingerprint, _ in current}
                if known is None:
                    self._seen_by_conversation[conversation] = current_fingerprints
                    LOGGER.info(
                        "snapshotted %s visible messages for %s",
                        len(current),
                        conversation,
                    )
                    continue
                for fingerprint, inbound in current:
                    if fingerprint not in known:
                        observed.append(inbound)
                self._seen_by_conversation[conversation] = _trim_seen(
                    known | current_fingerprints,
                    current_fingerprints,
                    self.settings.tracked_message_limit,
                )
            return tuple(observed)

    def send(self, message: OutboundMessage, *, dry_run: bool) -> bool:
        """Send one text message only after an exact target-title recheck."""

        if dry_run:
            LOGGER.info("dry-run send to %s: %s", message.conversation, message.text)
            return True
        if not self.settings.enable_live_send:
            LOGGER.error("refusing live send until explicit validation and opt-in")
            return False
        if message.conversation not in self.settings.whitelist:
            LOGGER.error("refusing send to non-whitelisted conversation: %s", message.conversation)
            return False
        with self._lock:
            try:
                client = self._require_client()
                if not self._open_exact_chat(client, message.conversation):
                    return False
                response = client.SendMsg(
                    msg=message.text,
                    who=message.conversation,
                    clear=True,
                    at=None,
                    exact=True,
                )
            except Exception:
                LOGGER.exception("wxauto4 send failed for %s", message.conversation)
                return False
        return _is_success_response(response)

    def _require_client(self) -> _WxAuto4Client:
        if self._client is not None:
            return self._client
        try:
            _prepare_comtypes_generation_cache()
            from wxauto4 import WeChat
        except ImportError as error:
            raise WindowsAdapterUnavailable(
                "wxauto4 is required for the Windows adapter; install the [windows] extra"
            ) from error
        try:
            self._client = WeChat(
                resize=True,
                debug=False,
                version=self.settings.window_title,
            )
        except Exception as error:
            raise WindowsAdapterUnavailable(
                "unable to attach to the configured desktop WeChat client"
            ) from error
        return self._client

    def _open_exact_chat(self, client: _WxAuto4Client, conversation: str) -> bool:
        try:
            client.ChatWith(who=conversation, exact=True)
            info = client.ChatInfo()
        except Exception:
            LOGGER.exception("cannot select desktop WeChat conversation %s", conversation)
            return False
        active_title = _field(info, "chat_name", "name", "nickname")
        if active_title != conversation:
            LOGGER.error(
                "refusing UI action: expected conversation %r but active title is %r",
                conversation,
                active_title,
            )
            return False
        return True

    def _incoming_visible_messages(
        self, client: _WxAuto4Client, conversation: str
    ) -> list[tuple[str, InboundMessage]]:
        try:
            messages = client.GetAllMessage()
        except Exception:
            LOGGER.exception("cannot read visible messages in %s", conversation)
            return []
        captured_at = datetime.now(UTC)
        result: list[tuple[str, InboundMessage]] = []
        for raw in messages:
            if _field(raw, "attr") != "friend" or _field(raw, "type") != "text":
                continue
            content = _field(raw, "content")
            if not content:
                continue
            sender = _field(raw, "sender")
            ui_id = _field(raw, "id")
            fingerprint = _visible_message_fingerprint(conversation, sender, content)
            result.append(
                (
                    fingerprint,
                    InboundMessage(
                        conversation=conversation,
                        text=content,
                        sender=sender or None,
                        message_id=ui_id or fingerprint,
                        received_at=captured_at,
                    ),
                )
            )
        return result


def _field(value: Any, *names: str) -> str:
    for name in names:
        candidate = value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)
        if isinstance(candidate, str):
            return candidate.strip()
    return ""


def _visible_message_fingerprint(conversation: str, sender: str, content: str) -> str:
    # UI IDs may change after switching chats, so deliberately omit them. This
    # can suppress an identical repeated text, which is safer than replying to
    # the same visible message multiple times.
    material = "\x1f".join((conversation, sender, content))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _trim_seen(known: set[str], current: set[str], limit: int) -> set[str]:
    """Bound memory while keeping all current visible message fingerprints."""

    if len(known) <= limit:
        return known
    retained = set(current)
    for item in known:
        if len(retained) >= limit:
            break
        retained.add(item)
    return retained


def _is_success_response(response: Any) -> bool:
    """Require an explicit backend success marker; ambiguous results fail closed."""

    if response is True:
        return True
    for field_name in ("success", "ok"):
        value = _field(response, field_name)
        if value.lower() in {"true", "1", "ok", "success"}:
            return True
    if isinstance(response, Mapping):
        value = response.get("success", response.get("ok"))
        return value is True
    value = getattr(response, "success", getattr(response, "ok", None))
    return value is True


def _prepare_comtypes_generation_cache() -> None:
    """Use a writable temp cache before wxauto4 imports ``comtypes.client``.

    A system-wide Python install can make comtypes fall back to a protected
    roaming-profile directory.  Supplying its namespace package up front keeps
    generated COM wrappers local and avoids changing the user's AppData ACLs.
    """

    try:
        import comtypes
    except ImportError:
        return
    existing = sys.modules.get("comtypes.gen")
    if existing is not None and getattr(existing, "__path__", None):
        return
    cache_path = Path(tempfile.gettempdir()) / "wechat-autoreply-lab" / "comtypes-gen"
    cache_path.mkdir(parents=True, exist_ok=True)
    generated = types.ModuleType("comtypes.gen")
    generated.__path__ = [str(cache_path)]
    sys.modules["comtypes.gen"] = generated
    comtypes.gen = generated
