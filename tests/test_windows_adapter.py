from dataclasses import dataclass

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

    def ChatWith(self, who: str, *, exact: bool = True):  # noqa: N802
        assert exact is True
        self.active = who

    def ChatInfo(self):  # noqa: N802
        return {"chat_name": self.active}

    def GetAllMessage(self):  # noqa: N802
        return self.messages.get(self.active, [])

    def SendMsg(self, *, msg, who, clear, at, exact):  # noqa: N802
        assert clear is True
        assert at is None
        assert exact is True
        self.sent.append((who, msg))
        return {"success": True}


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
