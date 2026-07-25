"""Guarded Windows WeChat adapter backed by visible UI automation.

All client operations run on one dedicated UI thread.  The adapter snapshots
allowlisted chats before arming optional callbacks, uses polling as a safe
fallback, and never sends to a title that cannot be revalidated exactly.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import logging
import sys
import tempfile
import types
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Protocol

from wechat_autoreply.adapters.base import AdapterCapabilities
from wechat_autoreply.adapters.serial_queue import SerializedUiQueue
from wechat_autoreply.domain.models import InboundMessage, OutboundMessage

LOGGER = logging.getLogger(__name__)
_CALLBACK_RECONCILE_SECONDS = 60.0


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
    command_timeout_seconds: float = 10.0
    receive_mode: str = "auto"

    def __post_init__(self) -> None:
        if not self.window_title.strip():
            raise ValueError("window_title must not be blank")
        if self.tracked_message_limit < 20:
            raise ValueError("tracked_message_limit must be at least 20")
        if self.command_timeout_seconds <= 0:
            raise ValueError("command_timeout_seconds must be positive")
        if self.receive_mode not in {"auto", "polling"}:
            raise ValueError("receive_mode must be 'auto' or 'polling'")
        if any(not isinstance(chat, str) or not chat.strip() for chat in self.whitelist):
            raise ValueError("whitelist must contain non-blank conversation titles")


@dataclass(slots=True)
class _TrackedSequence:
    tokens: list[str]
    identities: list[str]


@dataclass(frozen=True, slots=True)
class _CallbackItem:
    conversation: str
    sender: str
    content: str
    backend_id: str
    observed_at: datetime

    @property
    def token(self) -> str:
        return _semantic_token(self.sender, self.content)


class WindowsWeChatAdapter:
    """Read and send text through one serialized, fail-closed UI owner."""

    def __init__(
        self,
        settings: WindowsWeChatSettings | None = None,
        *,
        client: _WxAuto4Client | None = None,
        client_factory: Callable[[], _WxAuto4Client] | None = None,
    ) -> None:
        self.settings = settings or WindowsWeChatSettings()
        self._client = client
        self._client_factory = client_factory
        self._queue = SerializedUiQueue(timeout_seconds=self.settings.command_timeout_seconds)
        self._session_id = uuid.uuid4().hex
        self._next_identity = 0
        self._tracked: dict[str, _TrackedSequence] = {}
        self._snapshot_complete = False
        self._listeners_registered: set[str] = set()
        self._active_mode = "not_initialized"
        self._fallback_reason: str | None = None
        self._callback_lock = Lock()
        self._callback_items: deque[_CallbackItem] = deque()
        self._callback_reconcile: dict[str, deque[tuple[float, str]]] = defaultdict(deque)
        self._closed = False

    def poll_unread(self) -> Sequence[InboundMessage]:
        """Return new allowlisted messages after the startup safety snapshot."""

        return self._queue.submit(self._poll_unread)

    def send(self, message: OutboundMessage, *, dry_run: bool) -> bool:
        """Send one message after exact target and live-send checks."""

        if dry_run:
            LOGGER.info("dry-run send to %s", message.conversation)
            return True
        if not self.settings.enable_live_send:
            LOGGER.error("refusing live send until explicit validation and opt-in")
            return False
        if message.conversation not in self.settings.whitelist:
            LOGGER.error("refusing send to non-whitelisted conversation")
            return False
        return bool(self._queue.submit(lambda: self._send_live(message)))

    def capabilities(self) -> AdapterCapabilities:
        """Inspect the backend class without attaching when no client exists."""

        return _probe_capabilities(
            self._client,
            active_mode=self._active_mode,
            fallback_reason=self._fallback_reason,
        )

    def compatibility_report(self, conversation: str | None = None) -> dict[str, object]:
        """Run an explicit, zero-send compatibility probe on the UI thread."""

        if conversation is not None and conversation not in self.settings.whitelist:
            raise ValueError("compatibility conversation must be in the exact whitelist")
        return self._queue.submit(lambda: self._compatibility_report(conversation))

    def close(self) -> None:
        """Unregister listeners and stop the UI queue exactly once."""

        if self._closed:
            return
        self._closed = True
        try:
            self._queue.submit(self._close_client)
        finally:
            with self._callback_lock:
                self._callback_items.clear()
            self._queue.close()

    def _poll_unread(self) -> tuple[InboundMessage, ...]:
        client = self._require_client()
        if not self._snapshot_complete:
            for conversation in self.settings.whitelist:
                self._scan_conversation(client, conversation, emit=False)
            self._snapshot_complete = True
            self._arm_listeners(client)
            return ()

        callbacks = self._drain_callback_items()
        observed = list(callbacks)
        for conversation in self.settings.whitelist:
            observed.extend(self._scan_conversation(client, conversation, emit=True))
        return tuple(observed)

    def _send_live(self, message: OutboundMessage) -> bool:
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
        return _is_success_response(response)

    def _scan_conversation(
        self,
        client: _WxAuto4Client,
        conversation: str,
        *,
        emit: bool,
    ) -> list[InboundMessage]:
        if not self._open_exact_chat(client, conversation):
            return []
        raw_messages = self._incoming_raw_messages(client)
        tokens = [_semantic_token(sender, content) for sender, content, _ in raw_messages]
        previous = self._tracked.get(conversation)
        if previous is None:
            identities = [
                self._message_identity(client, backend_id, "poll")
                for _sender, _content, backend_id in raw_messages
            ]
            self._tracked[conversation] = _TrackedSequence(tokens, identities)
            return []

        overlap = _ordered_overlap(previous.tokens, tokens)
        if previous.tokens and tokens and overlap == 0:
            LOGGER.warning("visible message history changed without overlap; rebasing snapshot")
            identities = [
                self._message_identity(client, backend_id, "poll")
                for _sender, _content, backend_id in raw_messages
            ]
            self._tracked[conversation] = _TrackedSequence(
                tokens=tokens[-self.settings.tracked_message_limit :],
                identities=identities[-self.settings.tracked_message_limit :],
            )
            return []
        identities = previous.identities[len(previous.identities) - overlap :] if overlap else []
        identities.extend(
            self._message_identity(client, backend_id, "poll")
            for _sender, _content, backend_id in raw_messages[overlap:]
        )
        self._tracked[conversation] = _TrackedSequence(
            tokens=tokens[-self.settings.tracked_message_limit :],
            identities=identities[-self.settings.tracked_message_limit :],
        )
        if not emit:
            return []

        captured_at = datetime.now(UTC)
        result: list[InboundMessage] = []
        for index in range(overlap, len(raw_messages)):
            sender, content, _backend_id = raw_messages[index]
            token = tokens[index]
            if self._consume_callback_reconciliation(conversation, token):
                continue
            result.append(
                InboundMessage(
                    conversation=conversation,
                    text=content,
                    sender=sender or None,
                    message_id=identities[index],
                    received_at=captured_at,
                )
            )
        return result

    def _incoming_raw_messages(self, client: _WxAuto4Client) -> list[tuple[str, str, str]]:
        try:
            messages = client.GetAllMessage()
        except Exception:
            LOGGER.exception("cannot read visible messages")
            return []
        result: list[tuple[str, str, str]] = []
        for raw in messages:
            if _field(raw, "attr") != "friend" or _field(raw, "type") != "text":
                continue
            content = _field(raw, "content")
            if content:
                result.append((_field(raw, "sender"), content, _field(raw, "id")))
        return result

    def _arm_listeners(self, client: _WxAuto4Client) -> None:
        if self.settings.receive_mode == "polling":
            self._active_mode = "polling"
            self._fallback_reason = "polling_forced"
            return
        if not _supports_listener(client):
            self._active_mode = "polling_fallback"
            self._fallback_reason = "callback_api_unavailable"
            return
        try:
            add_listener = client.AddListenChat  # type: ignore[attr-defined]
            for conversation in self.settings.whitelist:
                _call_add_listener(
                    add_listener,
                    conversation,
                    self._listener_callback(conversation),
                )
                self._listeners_registered.add(conversation)
            # Some backends synchronously publish their existing view while
            # registering.  The startup snapshot owns that history, so discard it.
            with self._callback_lock:
                self._callback_items.clear()
            self._active_mode = "callback_with_poll_reconciliation"
            self._fallback_reason = None
        except Exception as error:
            LOGGER.warning("callback registration failed: %s", type(error).__name__)
            self._remove_listeners(client)
            self._active_mode = "polling_fallback"
            self._fallback_reason = f"callback_registration_failed:{type(error).__name__}"

    def _listener_callback(self, conversation: str) -> Callable[..., None]:
        def receive(*args: Any, **kwargs: Any) -> None:
            raw = kwargs.get("message") or kwargs.get("msg")
            if raw is None and args:
                raw = args[-1]
            sender = _field(raw, "sender")
            content = _field(raw, "content", "text")
            if not content or _field(raw, "attr") not in {"", "friend"}:
                return
            backend_id = _field(raw, "id")
            with self._callback_lock:
                self._callback_items.append(
                    _CallbackItem(
                        conversation=conversation,
                        sender=sender,
                        content=content,
                        backend_id=backend_id,
                        observed_at=datetime.now(UTC),
                    )
                )

        return receive

    def _drain_callback_items(self) -> list[InboundMessage]:
        with self._callback_lock:
            items = tuple(self._callback_items)
            self._callback_items.clear()
        now = monotonic()
        result: list[InboundMessage] = []
        for item in items:
            identity = self._message_identity(self._client, item.backend_id, "callback")
            self._callback_reconcile[_reconcile_key(item.conversation, item.token)].append(
                (now, identity)
            )
            result.append(
                InboundMessage(
                    conversation=item.conversation,
                    text=item.content,
                    sender=item.sender or None,
                    message_id=identity,
                    received_at=item.observed_at,
                )
            )
        return result

    def _consume_callback_reconciliation(self, conversation: str, token: str) -> bool:
        queue = self._callback_reconcile[_reconcile_key(conversation, token)]
        cutoff = monotonic() - _CALLBACK_RECONCILE_SECONDS
        while queue and queue[0][0] < cutoff:
            queue.popleft()
        if not queue:
            return False
        queue.popleft()
        return True

    def _new_identity(self, source: str) -> str:
        self._next_identity += 1
        return f"wxauto4:{self._session_id}:{source}:{self._next_identity}"

    def _message_identity(
        self,
        client: object | None,
        backend_id: str,
        source: str,
    ) -> str:
        if backend_id and _has_stable_ids(client):
            return f"wxauto4:backend:{backend_id}"
        return self._new_identity(source)

    def _require_client(self) -> _WxAuto4Client:
        if self._client is not None:
            return self._client
        if self._client_factory is not None:
            self._client = self._client_factory()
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
            active_title = _field(client.ChatInfo(), "chat_name", "name", "nickname")
        except Exception:
            LOGGER.exception("cannot select desktop WeChat conversation")
            return False
        if active_title != conversation:
            LOGGER.error("refusing UI action because the exact conversation did not match")
            return False
        return True

    def _compatibility_report(self, conversation: str | None) -> dict[str, object]:
        client = self._require_client()
        capabilities = _probe_capabilities(
            client,
            active_mode=self._active_mode,
            fallback_reason=self._fallback_reason,
        )
        checks: dict[str, object] = {
            "backend_import": True,
            "attached": True,
            "online": _safe_online_probe(client),
            "exact_chat": None,
            "message_read": None,
            "message_id_stable": None,
            "callback_listener": capabilities.supports_callback_listener,
            "send_attempted": False,
        }
        original = _field(client.ChatInfo(), "chat_name", "name", "nickname")
        try:
            if conversation is not None:
                exact = self._open_exact_chat(client, conversation)
                checks["exact_chat"] = exact
                if exact:
                    first = self._incoming_raw_messages(client)
                    second = self._incoming_raw_messages(client)
                    checks["message_read"] = True
                    first_ids = [item[2] for item in first]
                    second_ids = [item[2] for item in second]
                    checks["message_id_stable"] = (
                        bool(first_ids) and all(first_ids) and (first_ids == second_ids)
                    )
        finally:
            if original and conversation is not None and original != conversation:
                try:
                    client.ChatWith(who=original, exact=True)
                except Exception:
                    LOGGER.warning("compatibility probe could not restore the previous chat")
        wechat_version = _client_wechat_version(client)
        return {
            "compatible": bool(checks["online"] is not False)
            and (conversation is None or checks["exact_chat"] is True),
            "target_version": "4.1",
            "wechat_version": wechat_version,
            "wechat_4_1": bool(wechat_version and wechat_version.startswith("4.1")),
            "capabilities": capabilities.as_dict(),
            "checks": checks,
            "privacy": {
                "message_content_returned": False,
                "conversation_name_returned": False,
                "report_persisted": False,
            },
        }

    def _remove_listeners(self, client: _WxAuto4Client) -> None:
        remove = getattr(client, "RemoveListenChat", None)
        if not callable(remove):
            self._listeners_registered.clear()
            return
        for conversation in tuple(self._listeners_registered):
            try:
                remove(conversation)
            except Exception:
                LOGGER.warning("callback listener removal failed")
        self._listeners_registered.clear()

    def _close_client(self) -> None:
        if self._client is None:
            return
        self._remove_listeners(self._client)
        close = getattr(self._client, "Close", None)
        if callable(close):
            try:
                close()
            except Exception:
                LOGGER.warning("desktop adapter client close failed")


def probe_windows_backend() -> AdapterCapabilities:
    """Probe import-time capabilities without attaching to desktop WeChat."""

    try:
        _prepare_comtypes_generation_cache()
        from wxauto4 import WeChat
    except Exception as error:
        return AdapterCapabilities(
            backend_name="wxauto4",
            backend_version=_package_version("wxauto4"),
            available=False,
            supports_polling=False,
            supports_callback_listener=False,
            supports_exact_chat=False,
            supports_stable_message_id=False,
            supports_online_probe=False,
            active_mode="unavailable",
            fallback_reason=type(error).__name__,
        )
    return _probe_capabilities(
        WeChat,
        active_mode="polling_fallback",
        fallback_reason=(None if _supports_listener(WeChat) else "callback_api_unavailable"),
    )


def _probe_capabilities(
    target: object | None,
    *,
    active_mode: str,
    fallback_reason: str | None,
) -> AdapterCapabilities:
    return AdapterCapabilities(
        backend_name="wxauto4",
        backend_version=_package_version("wxauto4"),
        available=target is not None,
        supports_polling=bool(target and callable(getattr(target, "GetAllMessage", None))),
        supports_callback_listener=bool(target and _supports_listener(target)),
        supports_exact_chat=bool(target and callable(getattr(target, "ChatWith", None))),
        # wxauto4 exposes IDs but does not document their stability across chat switches.
        supports_stable_message_id=_has_stable_ids(target),
        supports_online_probe=bool(target and callable(getattr(target, "IsOnline", None))),
        active_mode=active_mode,
        wechat_version=_client_wechat_version(target),
        fallback_reason=fallback_reason,
    )


def _supports_listener(target: object) -> bool:
    return callable(getattr(target, "AddListenChat", None)) and callable(
        getattr(target, "RemoveListenChat", None)
    )


def _has_stable_ids(target: object | None) -> bool:
    return bool(target and getattr(target, "stable_message_ids", False) is True)


def _call_add_listener(
    operation: Callable[..., Any],
    conversation: str,
    callback: Callable[..., None],
) -> None:
    try:
        operation(who=conversation, callback=callback)
    except TypeError:
        operation(conversation, callback)


def _ordered_overlap(previous: Sequence[str], current: Sequence[str]) -> int:
    """Return the longest previous suffix that equals a current prefix."""

    for length in range(min(len(previous), len(current)), 0, -1):
        if list(previous[-length:]) == list(current[:length]):
            return length
    return 0


def _semantic_token(sender: str, content: str) -> str:
    return hashlib.sha256(f"{sender}\x1f{content}".encode()).hexdigest()


def _reconcile_key(conversation: str, token: str) -> str:
    return hashlib.sha256(f"{conversation}\x1f{token}".encode()).hexdigest()


def _field(value: Any, *names: str) -> str:
    for name in names:
        candidate = value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)
        if isinstance(candidate, str):
            return candidate.strip()
    return ""


def _safe_online_probe(client: object) -> bool | None:
    operation = getattr(client, "IsOnline", None)
    if not callable(operation):
        return None
    try:
        return bool(operation())
    except Exception:
        return False


def _client_wechat_version(client: object | None) -> str | None:
    if client is None:
        return None
    direct = _field(client, "version", "wechat_version")
    if direct:
        return direct
    path = getattr(client, "path", None)
    if not isinstance(path, (str, Path)) or not str(path):
        return None
    try:
        import win32api

        info = win32api.GetFileVersionInfo(str(path), "\\")
        parts = (
            info["FileVersionMS"] >> 16,
            info["FileVersionMS"] & 0xFFFF,
            info["FileVersionLS"] >> 16,
            info["FileVersionLS"] & 0xFFFF,
        )
        return ".".join(str(item) for item in parts)
    except Exception:
        return None


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _is_success_response(response: Any) -> bool:
    if response is True:
        return True
    for field_name in ("success", "ok"):
        value = _field(response, field_name)
        if value.lower() in {"true", "1", "ok", "success"}:
            return True
    if isinstance(response, Mapping):
        return response.get("success", response.get("ok")) is True
    return getattr(response, "success", getattr(response, "ok", None)) is True


def _prepare_comtypes_generation_cache() -> None:
    """Use a writable temp cache before wxauto4 imports comtypes.client."""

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
