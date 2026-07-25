"""Adapters for chat transports and local test doubles."""

from wechat_autoreply.adapters.base import AdapterCapabilities, ChatAdapter
from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.adapters.windows_wechat import WindowsWeChatAdapter

__all__ = [
    "AdapterCapabilities",
    "ChatAdapter",
    "InMemoryChatAdapter",
    "WindowsWeChatAdapter",
]
