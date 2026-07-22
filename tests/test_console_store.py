from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.application.worker import AutoReplyWorker
from wechat_autoreply.domain.models import InboundMessage, Rule
from wechat_autoreply.infrastructure.console_store import SQLiteConsoleStore
from wechat_autoreply.infrastructure.storage import SQLiteStateStore


def test_console_store_creates_safe_defaults_and_persists_operations(tmp_path) -> None:
    store = SQLiteConsoleStore(tmp_path / "console.db")

    initial = store.load_configuration()

    assert initial.runtime.dry_run
    assert initial.whitelist == ()
    assert initial.runtime.adapter_kind == "windows_wechat_ui"

    assert store.replace_whitelist(["测试联系人", "测试群"]) == ("测试联系人", "测试群")
    store.save_rule(Rule("greeting", ["你好"], "已收到", priority=10))
    store.save_rule(Rule("greeting-followup", ["你好"], "稍后联系", priority=10))
    store.reorder_rules(["greeting-followup", "greeting"])
    loaded = store.load_configuration()

    assert loaded.whitelist == ("测试联系人", "测试群")
    assert [rule.name for rule in loaded.rules] == ["greeting-followup", "greeting"]
    assert loaded.rules[1].reply_text == "已收到"


def test_console_store_migrates_audit_previews_and_does_not_store_model_secret(tmp_path) -> None:
    database_path = tmp_path / "console.db"
    store = SQLiteConsoleStore(database_path)
    store.save_model_profile(
        enabled=True,
        provider="custom",
        base_url="https://example.test/v1",
        model="safe-model",
        credential_name="operator-key",
    )

    worker = AutoReplyWorker(
        adapter=InMemoryChatAdapter(),
        reply_engine=ReplyEngine(whitelist=["已授权会话"]),
        store=SQLiteStateStore(database_path),
    )
    worker.process(
        InboundMessage(
            conversation="13812345678",
            text="验证码 123456，api_key=not-for-storage",
            received_at=datetime(2026, 7, 22, tzinfo=UTC),
        )
    )

    [record] = store.state_store.list_audit()
    assert "13812345678" not in (record.conversation_preview or "")
    assert "123456" not in (record.message_preview or "")
    assert "not-for-storage" not in (record.message_preview or "")

    with sqlite3.connect(database_path) as connection:
        persisted = " ".join(
            str(value) for row in connection.execute("SELECT * FROM model_profile") for value in row
        )
    assert "operator-key" in persisted
    assert "not-for-storage" not in persisted


def test_console_store_rejects_duplicate_whitelist_entries(tmp_path) -> None:
    store = SQLiteConsoleStore(tmp_path / "console.db")

    try:
        store.replace_whitelist(["测试联系人", "测试联系人"])
    except ValueError as error:
        assert "duplicate" in str(error)
    else:
        raise AssertionError("duplicate conversations must be rejected")
