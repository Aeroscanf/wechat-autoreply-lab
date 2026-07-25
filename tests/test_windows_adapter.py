from dataclasses import dataclass
from threading import get_ident

from wechat_autoreply.adapters.windows_wechat import (
    WindowsWeChatAdapter,
    WindowsWeChatSettings,
)
from wechat_autoreply.domain.models import OutboundMessage


@dataclass
class FakeMessage:
    attr: str
    type: str
    sender: str
    content: str
    id: str


class FakeWxAutoClient:
    def __init__(self) -> None:
        self.active = ""
        self.messages: dict[str, list[FakeMessage]] = {"Test": []}
        self.sent: list[tuple[str, str]] = []
        self.operation_threads: list[int] = []
        self.version = "4.1.2.3"

    def ChatWith(self, who: str, *, exact: bool = True):  # noqa: N802
        self.operation_threads.append(get_ident())
        assert exact is True
        self.active = who

    def ChatInfo(self):  # noqa: N802
        self.operation_threads.append(get_ident())
        return {"chat_name": self.active}

    def GetAllMessage(self):  # noqa: N802
        self.operation_threads.append(get_ident())
        return self.messages.get(self.active, [])

    def SendMsg(self, *, msg, who, clear, at, exact):  # noqa: N802
        self.operation_threads.append(get_ident())
        assert clear is True
        assert at is None
        assert exact is True
        self.sent.append((who, msg))
        return {"success": True}

    def IsOnline(self):  # noqa: N802
        self.operation_threads.append(get_ident())
        return True


class ListeningFakeWxAutoClient(FakeWxAutoClient):
    def __init__(self, *, fail_registration: bool = False) -> None:
        super().__init__()
        self.callbacks = {}
        self.fail_registration = fail_registration

    def AddListenChat(self, who, callback):  # noqa: N802
        self.operation_threads.append(get_ident())
        if self.fail_registration:
            raise RuntimeError("listener unavailable")
        self.callbacks[who] = callback

    def RemoveListenChat(self, who):  # noqa: N802
        self.operation_threads.append(get_ident())
        self.callbacks.pop(who, None)


def test_adapter_snapshots_then_returns_only_new_incoming_text_messages() -> None:
    client = FakeWxAutoClient()
    client.messages["Test"] = [FakeMessage("friend", "text", "Alice", "old", "1")]
    adapter = WindowsWeChatAdapter(WindowsWeChatSettings(whitelist=("Test",)), client=client)

    assert adapter.poll_unread() == ()
    client.messages["Test"][0].id = "different-ui-id"
    assert adapter.poll_unread() == ()
    client.messages["Test"].append(FakeMessage("friend", "text", "Alice", "new", "2"))
    client.messages["Test"].append(FakeMessage("self", "text", "Me", "mine", "3"))

    messages = adapter.poll_unread()

    assert [message.text for message in messages] == ["new"]
    assert messages[0].conversation == "Test"
    adapter.close()


def test_adapter_dry_run_and_live_send_respect_whitelist() -> None:
    client = FakeWxAutoClient()
    adapter = WindowsWeChatAdapter(
        WindowsWeChatSettings(whitelist=("Test",), enable_live_send=True), client=client
    )

    assert adapter.send(OutboundMessage("Test", "hello"), dry_run=True) is True
    assert client.sent == []
    assert adapter.send(OutboundMessage("Test", "hello"), dry_run=False) is True
    assert client.sent == [("Test", "hello")]
    assert adapter.send(OutboundMessage("Other", "no"), dry_run=False) is False
    adapter.close()


def test_adapter_distinguishes_identical_repeated_messages_and_sliding_window() -> None:
    client = FakeWxAutoClient()
    client.messages["Test"] = [
        FakeMessage("friend", "text", "Alice", "a", "1"),
        FakeMessage("friend", "text", "Alice", "b", "2"),
    ]
    adapter = WindowsWeChatAdapter(WindowsWeChatSettings(whitelist=("Test",)), client=client)
    assert adapter.poll_unread() == ()

    client.messages["Test"] = [
        FakeMessage("friend", "text", "Alice", "b", "changed"),
        FakeMessage("friend", "text", "Alice", "same", "3"),
        FakeMessage("friend", "text", "Alice", "same", "4"),
    ]
    messages = adapter.poll_unread()

    assert [message.text for message in messages] == ["same", "same"]
    assert messages[0].message_id != messages[1].message_id
    adapter.close()


def test_callback_and_poll_reconciliation_delivers_one_message() -> None:
    client = ListeningFakeWxAutoClient()
    adapter = WindowsWeChatAdapter(WindowsWeChatSettings(whitelist=("Test",)), client=client)
    assert adapter.poll_unread() == ()
    assert adapter.capabilities().active_mode == "callback_with_poll_reconciliation"

    incoming = FakeMessage("friend", "text", "Alice", "callback", "9")
    client.callbacks["Test"](incoming)
    client.messages["Test"].append(incoming)

    messages = adapter.poll_unread()

    assert [message.text for message in messages] == ["callback"]
    adapter.close()
    assert client.callbacks == {}


def test_listener_registration_failure_falls_back_to_polling() -> None:
    client = ListeningFakeWxAutoClient(fail_registration=True)
    adapter = WindowsWeChatAdapter(WindowsWeChatSettings(whitelist=("Test",)), client=client)

    assert adapter.poll_unread() == ()

    capabilities = adapter.capabilities()
    assert capabilities.active_mode == "polling_fallback"
    assert capabilities.fallback_reason == "callback_registration_failed:RuntimeError"
    adapter.close()


def test_all_client_operations_run_on_one_ui_thread() -> None:
    client = FakeWxAutoClient()
    adapter = WindowsWeChatAdapter(
        WindowsWeChatSettings(whitelist=("Test",), enable_live_send=True),
        client=client,
    )

    adapter.poll_unread()
    assert adapter.send(OutboundMessage("Test", "hello"), dry_run=False)
    adapter.compatibility_report("Test")
    adapter.close()

    assert len(set(client.operation_threads)) == 1
    assert client.operation_threads[0] != get_ident()


def test_compatibility_report_is_redacted_and_never_sends() -> None:
    client = FakeWxAutoClient()
    client.messages["Test"] = [FakeMessage("friend", "text", "Alice", "secret body", "stable-id")]
    adapter = WindowsWeChatAdapter(WindowsWeChatSettings(whitelist=("Test",)), client=client)

    report = adapter.compatibility_report("Test")
    adapter.close()

    assert report["wechat_4_1"] is True
    assert report["checks"]["send_attempted"] is False
    assert report["privacy"]["message_content_returned"] is False
    assert "secret body" not in str(report)
    assert "Test" not in str(report)
    assert client.sent == []
