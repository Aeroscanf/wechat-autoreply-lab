from datetime import UTC, datetime

from wechat_autoreply.adapters.fake import InMemoryChatAdapter
from wechat_autoreply.application.reply_engine import ReplyEngine
from wechat_autoreply.application.worker import AutoReplyWorker
from wechat_autoreply.domain.models import InboundMessage
from wechat_autoreply.infrastructure.storage import SQLiteStateStore


def test_worker_dry_runs_one_whitelisted_message_and_deduplicates(tmp_path) -> None:
    received = datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
    message = InboundMessage(conversation="Test", text="hello", received_at=received)
    adapter = InMemoryChatAdapter([message, message])
    store = SQLiteStateStore(tmp_path / "state.sqlite")
    worker = AutoReplyWorker(
        adapter=adapter,
        reply_engine=ReplyEngine(whitelist=["Test"]),
        store=store,
        dry_run=True,
    )

    results = worker.poll_once()

    assert [result.outcome for result in results] == ["dry_run", "duplicate_ignored"]
    assert len(adapter.dry_run_attempts) == 1
    assert adapter.dry_run_attempts[0].conversation == "Test"


def test_worker_never_sends_to_non_whitelisted_conversation(tmp_path) -> None:
    adapter = InMemoryChatAdapter([InboundMessage(conversation="No", text="hello")])
    worker = AutoReplyWorker(
        adapter=adapter,
        reply_engine=ReplyEngine(whitelist=["Yes"]),
        store=SQLiteStateStore(tmp_path / "state.sqlite"),
    )

    result = worker.poll_once()

    assert result[0].outcome == "conversation_not_whitelisted"
    assert not adapter.dry_run_attempts


def test_worker_rechecks_pause_before_sending(tmp_path) -> None:
    adapter = InMemoryChatAdapter([InboundMessage(conversation="Test", text="hello")])
    worker = AutoReplyWorker(
        adapter=adapter,
        reply_engine=ReplyEngine(whitelist=["Test"]),
        store=SQLiteStateStore(tmp_path / "state.sqlite"),
        send_allowed=lambda: False,
    )

    result = worker.poll_once()

    assert result[0].outcome == "paused_before_send"
    assert not adapter.dry_run_attempts


def test_worker_pauses_owner_after_adapter_failure(tmp_path) -> None:
    class FailingAdapter:
        def poll_unread(self):
            raise TimeoutError("UI command timed out")

    failures = []
    worker = AutoReplyWorker(
        adapter=FailingAdapter(),
        reply_engine=ReplyEngine(whitelist=["Test"]),
        store=SQLiteStateStore(tmp_path / "state.sqlite"),
        adapter_failed=lambda: failures.append(True),
    )

    assert worker.poll_once() == ()
    assert failures == [True]
