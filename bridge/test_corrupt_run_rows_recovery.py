"""B197 (継続モード/N1-N2): active_runs / finished_runs の壊れた1行で起動時復元が全滅する。

実測（修正前・隔離DB）: active_runs に pid が非数値の行が1つ混じると
`StateStore.list_active_runs()` が ValueError で落ち、lifespan が丸ごと中断して
`RunQueue.attach()`（再起動前のキュー項目の復元）と `watch_adopted_run()` /
`recover_stale()`（adopted run の完了通知）が一度も走らなかった。
キュー項目は DB に残っているのに API からは消えたまま = N2 の指示が永久に dispatch されない。
"""

import json
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_runtime(tmp_path, monkeypatch):
    db = str(tmp_path / "bridge_state.db")
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", db)
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._last_runs.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._last_runs.clear()


def _thread(thread_id: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-12T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _insert_active_run(db_path: str, thread_id: str, pid, started_at: float) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO active_runs (thread_id, pid, started_at, agent) VALUES (?, ?, ?, 'hermes')",
            (thread_id, pid, started_at),
        )


def test_list_active_runs_skips_corrupt_pid_row():
    """壊れた pid の行は読み飛ばし、正常な行だけ返す（例外にしない）。"""
    store = StateStore()
    _insert_active_run(store.db_path, "hermes:bad", "oops", time.time())
    _insert_active_run(store.db_path, "hermes:ok", 12345, time.time())

    rows = store.list_active_runs()
    assert [r["thread_id"] for r in rows] == ["hermes:ok"]
    assert rows[0]["pid"] == 12345


def test_adopt_persisted_runs_survives_corrupt_row():
    """壊れた行が混じっても adopt は落ちず、正常行（生死どちらも）を処理する。"""
    store = StateStore()
    ReplyDispatcher.attach_store(store)
    now = time.time()
    _insert_active_run(store.db_path, "hermes:bad", "oops", now)
    _insert_active_run(store.db_path, "hermes:alive", os.getpid(), now)
    _insert_active_run(store.db_path, "hermes:dead", 99999999, now)

    adopted = ReplyDispatcher.adopt_persisted_runs(store)  # 旧コードでは ValueError

    assert [r["thread_id"] for r in adopted] == ["hermes:alive"]
    assert ReplyDispatcher.adopted_pid("hermes:alive") == os.getpid()
    # 死んでいた run は消える行の掃除だけにせず、終了記録（通知の根拠）を残す
    history = store.list_finished_run_history(thread_id="hermes:dead")
    assert len(history) == 1
    # 壊れた行は adopt されない（実行中の偽装をしない）
    assert ReplyDispatcher.adopted_pid("hermes:bad") is None
    with sqlite3.connect(store.db_path) as conn:
        alive_row = conn.execute("SELECT start_ticks FROM active_runs WHERE thread_id='hermes:alive'").fetchone()
    assert alive_row is not None and alive_row[0] is not None


def test_list_finished_runs_skips_corrupt_row():
    """壊れた exit_code の行で finished_runs の復元が全滅しない。"""
    store = StateStore()
    now = time.time()
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO finished_runs (thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
            "VALUES ('hermes:bad', 'hermes', 1, ?, ?, 'oops', '', '')",
            (now, now + 1),
        )
        conn.execute(
            "INSERT INTO finished_runs (thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
            "VALUES ('hermes:ok', 'hermes', 2, ?, ?, 0, '', '')",
            (now, now + 2),
        )
        conn.execute(
            "INSERT INTO finished_run_history (thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
            "VALUES ('hermes:bad', 'hermes', 1, ?, ?, 'oops', '', '')",
            (now, now + 1),
        )
        conn.execute(
            "INSERT INTO finished_run_history (thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
            "VALUES ('hermes:ok', 'hermes', 2, ?, ?, 0, '', '')",
            (now, now + 2),
        )

    latest = store.list_finished_runs()
    assert [r["thread_id"] for r in latest] == ["hermes:ok"]
    history = store.list_finished_run_history()
    assert [r["thread_id"] for r in history] == ["hermes:ok"]


def test_startup_restores_queue_even_when_adopt_fails(monkeypatch):
    """起動時: adopt が例外になっても RunQueue.attach（キューの復元）は実行される。"""
    # pytest 実行中なので lifespan は watch/recover（実プロセス監視）を飛ばし、attach の段だけ通る
    store = StateStore()
    thread = _thread("hermes:h1")
    store.add_run_queue_item(
        item_id="item-1",
        thread_id=thread.id,
        message="queued-before-restart",
        created_at=time.time(),
        thread_json=json.dumps(thread.model_dump(mode="json"), ensure_ascii=False),
    )

    def _boom(cls, s):
        raise RuntimeError("adopt exploded")

    monkeypatch.setattr(ReplyDispatcher, "adopt_persisted_runs", classmethod(_boom))

    from fastapi.testclient import TestClient
    from agent_inbox_bridge.main import app

    with TestClient(app):
        # 旧コード: lifespan の try が丸ごと中断して attach されず count=0（DB に行が残ったまま）
        assert RunQueue.count("hermes:h1") == 1
        items = RunQueue.items("hermes:h1")
        assert items[0]["message"] == "queued-before-restart"
