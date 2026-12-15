"""B55: 実行中キューの sqlite 永続化と再起動時の stale 再 dispatch を固定する。"""

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ExecPolicy, ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()


def _thread(thread_id: str = "hermes:h1", exec_policy: ExecPolicy = "yolo") -> ThreadSummary:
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
        exec_policy=exec_policy,
    )


def test_enqueue_persists_and_restart_restores(tmp_path):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)

    a = RunQueue.enqueue(_thread(exec_policy="standard"), "first")
    b = RunQueue.enqueue(_thread(), "second")
    assert store.count_run_queue_items() == 2

    # 再起動の再現: メモリを捨てて同じ DB から復元する
    RunQueue.reset()
    assert RunQueue.count("hermes:h1") == 0
    loaded = RunQueue.attach(StateStore(db))
    assert loaded == 2

    items = RunQueue.items("hermes:h1")
    assert [i["message"] for i in items] == ["first", "second"]
    assert [i["id"] for i in items] == [a.id, b.id]
    # enqueue 時点のポリシー/workspace スナップショットも復元される
    assert items[0]["thread_id"] == "hermes:h1"
    restored_tip = RunQueue._items["hermes:h1"][0]
    assert restored_tip.thread.exec_policy == "standard"
    assert restored_tip.thread.workspace == os.path.expanduser("~")


def test_remove_deletes_persisted_row(tmp_path):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)

    a = RunQueue.enqueue(_thread(), "keep")
    b = RunQueue.enqueue(_thread(), "drop")
    assert RunQueue.remove("hermes:h1", b.id) is True
    assert store.count_run_queue_items() == 1

    RunQueue.reset()
    assert RunQueue.attach(StateStore(db)) == 1
    assert [i["id"] for i in RunQueue.items("hermes:h1")] == [a.id]


def test_recover_dispatches_stale_head_after_restart(tmp_path, monkeypatch):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(exec_policy="standard"), "stale-1")
    RunQueue.enqueue(_thread(), "stale-2")

    # 再起動（メモリ消失）→ DB から復元 → 実行中 run は無い
    RunQueue.reset()
    RunQueue.attach(StateStore(db))

    calls = []
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(
        ReplyDispatcher,
        "dispatch",
        classmethod(lambda cls, t, m: calls.append((t.exec_policy, m)) or 4242),
    )

    started = RunQueue.recover_stale()
    assert started == [{"thread_id": "hermes:h1", "pid": 4242}]
    assert calls == [("standard", "stale-1")]
    # dispatch 済みの先頭はメモリ/DB の両方から消え、2件目は残る
    assert [i["message"] for i in RunQueue.items("hermes:h1")] == ["stale-2"]
    assert store.count_run_queue_items() == 1


def test_recover_skips_thread_with_live_run(tmp_path, monkeypatch):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "pending")

    calls = []
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: True))
    monkeypatch.setattr(
        ReplyDispatcher, "dispatch", classmethod(lambda cls, t, m: calls.append(m) or 1)
    )

    assert RunQueue.recover_stale() == []
    assert calls == []
    assert RunQueue.count("hermes:h1") == 1
    assert store.count_run_queue_items() == 1


def test_recover_drops_item_that_fails_to_start(tmp_path, monkeypatch):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    # B176: 共有 ID `hermes:h1` は先行テストの reaper スレッドが「終了後の pump」で
    # 起こし得るため、このテスト専用の ID を使う。他テストの fake プロセス（sleep 0.3s 等）の
    # reaper が本テストの monkeypatch（is_running=False / dispatch=Failure）越しに
    # このキューの先頭を横取りすると started=[] で flake する
    # （実測: full pytest で `assert []` / test_queue_persist.py:146）。
    tid = "hermes:recover-fail-isolated"
    RunQueue.enqueue(_thread(thread_id=tid), "boom")

    def _fail(cls, t, m):
        raise FileNotFoundError("hermes binary not found")

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(_fail))

    started = RunQueue.recover_stale()
    assert started and started[0]["pid"] is None
    assert "hermes binary not found" in started[0]["error"]
    assert RunQueue.count(tid) == 0
    assert store.count_run_queue_items() == 0


def test_broken_row_is_pruned_on_attach(tmp_path):
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    store.add_run_queue_item("bad", "hermes:h1", "x", 1.0, json.dumps({}))  # 必須項目欠落
    store.add_run_queue_item("good", "hermes:h1", "ok", 2.0, _thread().model_dump_json())

    assert RunQueue.attach(StateStore(db)) == 1
    assert [i["id"] for i in RunQueue.items("hermes:h1")] == ["good"]
    assert store.count_run_queue_items() == 1


def test_api_enqueue_is_persisted(client, monkeypatch):
    """API 経由で積んだ項目も DB に残り、再起動後に GET /queue で見える。"""
    db = os.environ["AGENT_INBOX_STATE_DB"]
    RunQueue.attach(StateStore(db))
    headers = _get_auth_headers(client)

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: True))
    r = client.post(
        "/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "persisted"}
    )
    assert r.status_code == 202 and r.json()["status"] == "queued"
    assert StateStore(db).count_run_queue_items() == 1

    # 再起動の再現
    RunQueue.reset()
    RunQueue.attach(StateStore(db))
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers).json()
    assert q["total"] == 1
    assert [i["message"] for i in q["items"]] == ["persisted"]


def test_real_db_table_created(tmp_path):
    """既存DBと同じスキーマで run_queue が自動マイグレーションされる。"""
    db = str(tmp_path / "legacy.db")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.commit()
    con.close()

    store = StateStore(db)
    with sqlite3.connect(db) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(run_queue)")]
        active_cols = [row[1] for row in conn.execute("PRAGMA table_info(active_runs)")]
    assert cols[:4] == ["id", "thread_id", "message", "created_at"]
    # B74: 実行中 run のメタデータ列（adopted run の終了を通知として残すため）
    # B82: start_ticks は pid 再利用の検出用（pid + 起動時刻で run を同一視する）
    # B111: query_file は対応付け前の作成 run を再起動後に照合するため
    assert active_cols == [
        "thread_id", "pid", "started_at", "agent", "log_path", "cwd", "start_ticks",
        "query_file",
    ]
    assert store.count_run_queue_items() == 0


def test_adopted_live_run_blocks_redispatch(tmp_path, monkeypatch):
    """再起動時に生きている run は二重 dispatch せず、終了後にキューを続行する。"""
    import subprocess as sp

    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "next")

    sleeper = sp.Popen(["sleep", "1.5"])
    store.set_active_run("hermes:h1", sleeper.pid, 1.0)
    ReplyDispatcher.attach_store(store)
    adopted = ReplyDispatcher.adopt_persisted_runs(store)
    assert [a["pid"] for a in adopted] == [sleeper.pid]
    assert ReplyDispatcher.is_running("hermes:h1") is True

    calls = []
    monkeypatch.setattr(
        ReplyDispatcher, "dispatch", classmethod(lambda cls, t, m: calls.append(m) or 777)
    )
    started = RunQueue.recover_stale()
    assert started == [{"thread_id": "hermes:h1", "pid": None, "adopted": sleeper.pid}]
    assert calls == []  # run 生存中は dispatch しない
    assert RunQueue.count("hermes:h1") == 1

    # run が終わると watcher が active_runs を掃除し、次の項目を dispatch する
    sleeper.wait(timeout=10)
    deadline = __import__("time").time() + 5
    while __import__("time").time() < deadline and not calls:
        __import__("time").sleep(0.1)
    assert calls == ["next"]
    assert ReplyDispatcher.is_running("hermes:h1") is False
    assert store.list_active_runs() == []


def test_adopted_dead_run_is_pruned_and_head_dispatched(tmp_path, monkeypatch):
    """pid が既に消えている場合は stale として先頭を再 dispatch する。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "stale")

    store.set_active_run("hermes:h1", 999999, 1.0)  # 確実に存在しない pid
    ReplyDispatcher.attach_store(store)

    assert ReplyDispatcher.adopt_persisted_runs(store) == []
    assert store.list_active_runs() == []

    calls = []
    monkeypatch.setattr(
        ReplyDispatcher, "dispatch", classmethod(lambda cls, t, m: calls.append(m) or 5)
    )
    assert RunQueue.recover_stale() == [{"thread_id": "hermes:h1", "pid": 5}]
    assert calls == ["stale"]
    assert store.count_run_queue_items() == 0


def test_dispatch_persists_active_pid_and_reap_clears(tmp_path, monkeypatch):
    """実 dispatch で active_runs が立ち、終了時に消える。"""
    import stat
    import time as _time

    db = str(tmp_path / "state.db")
    store = StateStore(db)
    fake = tmp_path / "fake_hermes.sh"
    fake.write_text("#!/usr/bin/env bash\nsleep 0.4\nexit 0\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HERMES_BIN", str(fake))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    ReplyDispatcher.attach_store(store)
    try:
        pid = ReplyDispatcher.dispatch(_thread(), "hello")
        assert [r["pid"] for r in store.list_active_runs()] == [pid]
        deadline = _time.time() + 10
        while _time.time() < deadline and store.list_active_runs():
            _time.sleep(0.05)
        assert store.list_active_runs() == []
        assert ReplyDispatcher.is_running("hermes:h1") is False
    finally:
        ReplyDispatcher.attach_store(None)
