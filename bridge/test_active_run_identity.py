"""B82: bridge 起動時の active_runs 復元は pid の生存だけで run を同一視していた。

実測（2026-12-13、修正前）:
- bridge 停止中に run が終わった（pid 死亡）→ 行を消すだけで終了記録が無く、
  `GET /runs?finished_only=true&since=0` が 0 件 → 完了通知(N1)が永久に落ちる。
- pid が別プロセスに再利用されている → そのまま adopt され running=true の幻の run になり、
  その無関係プロセスが終わった時に偽の完了通知が出る（スレッドは reply 409 で詰まる）。

修正: dispatch 時に pid の起動時刻（/proc/<pid>/stat の starttime）も永続化し、起動時の復元で
pid + starttime を照合する。死亡 / 不一致の run は「bridge 停止中に終わった run」として
終了記録（exit_code は観測できないので None）を残してから行を捨てる。
"""

import os
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app  # noqa: E402

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    RunQueue,
    _proc_start_ticks,
)
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(scope="function")
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(tmp_path / "missing_brain"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    yield TestClient(app)
    _clear_memory()
    ReplyDispatcher._store = None
    RunQueue.reset()


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _boot(store: StateStore) -> list:
    """新 bridge の boot 相当（attach → adopt）。"""
    ReplyDispatcher.attach_store(store)
    return ReplyDispatcher.adopt_persisted_runs(store)


def _spawn_survivor(seconds: float = 60.0) -> subprocess.Popen:
    return subprocess.Popen(["sleep", str(seconds)], start_new_session=True)


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)


def _auth_headers(client: TestClient) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    jwt_token = client.post("/api/v1/pair/exchange", json={"pair_token": tok}).json()["access_token"]
    return {"Authorization": f"Bearer {jwt_token}"}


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


def test_dead_pid_row_becomes_finished_run(client):
    """停止中に終わった run も完了通知の対象に載る（修正前は 0 件で永久に落ちた）。"""
    store = _store()
    gone = subprocess.Popen(["sleep", "0.1"])
    gone.wait()
    store.set_active_run(
        "hermes:dead1",
        gone.pid,
        time.time() - 90,
        agent="hermes",
        log_path="/tmp/probe-dead.log",
        cwd="/tmp/ws",
    )

    assert _boot(store) == []
    headers = _auth_headers(client)
    r = client.get("/api/v1/runs?finished_only=true&since=0", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    run = body["runs"][0]
    assert run["thread_id"] == "hermes:dead1"
    assert run["agent"] == "hermes"
    assert run["running"] is False
    assert run["exit_code"] is None  # spawn していないので推測しない
    assert run["workspace"] == "/tmp/ws"
    # 孤児行は残らない / 永続側にも通知の根拠が残る
    assert store.list_active_runs() == []
    assert [x["thread_id"] for x in store.list_finished_runs()] == ["hermes:dead1"]
    assert len(store.list_finished_run_history()) == 1
    # 二重記録しない
    assert ReplyDispatcher.record_adopted_exit("hermes:dead1", gone.pid) is None
    assert len(store.list_finished_run_history()) == 1


def test_reused_pid_is_not_adopted_as_running(client):
    """pid が別プロセスに再利用されていたら adopt しない（幻の実行中・偽通知の防止）。"""
    store = _store()
    bystander = _spawn_survivor()
    try:
        stale = (_proc_start_ticks(bystander.pid) or 1) - 1000
        store.set_active_run(
            "hermes:reuse1",
            bystander.pid,
            time.time() - 300,
            agent="hermes",
            log_path="/tmp/probe-reuse.log",
            cwd="/tmp/ws",
            start_ticks=stale,
        )
        assert _boot(store) == []
        assert ReplyDispatcher.adopted_pid("hermes:reuse1") is None
        assert ReplyDispatcher.is_running("hermes:reuse1") is False
        assert store.get_active_run("hermes:reuse1") is None
        assert bystander.poll() is None  # 無関係プロセスは殺さない
        finished = {r["thread_id"]: r for r in ReplyDispatcher.finished_runs(since=0)}
        assert "hermes:reuse1" in finished
        assert finished["hermes:reuse1"]["exit_code"] is None
    finally:
        _kill(bystander)


def test_live_run_with_matching_start_ticks_is_adopted(client):
    """本物の再起動跨ぎ run（pid + starttime 一致）は従来どおり引き継ぐ。"""
    store = _store()
    survivor = _spawn_survivor()
    try:
        store.set_active_run(
            "hermes:live1",
            survivor.pid,
            time.time() - 20,
            agent="hermes",
            log_path="/tmp/probe-live.log",
            cwd="/tmp/ws",
            start_ticks=_proc_start_ticks(survivor.pid),
        )
        adopted = _boot(store)
        assert [r["thread_id"] for r in adopted] == ["hermes:live1"]
        assert ReplyDispatcher.adopted_pid("hermes:live1") == survivor.pid
        assert ReplyDispatcher.is_running("hermes:live1") is True
        assert ReplyDispatcher.finished_runs(since=0) == []
        assert store.get_active_run("hermes:live1") is not None
        assert survivor.poll() is None
    finally:
        _kill(survivor)


def test_legacy_row_without_ticks_is_adopted_and_backfilled(client):
    """B82 以前の行（start_ticks=NULL）は従来どおり adopt し、次回検証用に起動時刻を補完する。"""
    store = _store()
    survivor = _spawn_survivor()
    try:
        store.set_active_run(
            "hermes:legacy1",
            survivor.pid,
            time.time() - 10,
            agent="hermes",
            log_path="/tmp/probe-legacy.log",
            cwd="/tmp/ws",
        )
        assert store.get_active_run("hermes:legacy1")["start_ticks"] is None
        assert [r["thread_id"] for r in _boot(store)] == ["hermes:legacy1"]
        row = store.get_active_run("hermes:legacy1")
        assert row is not None
        assert row["start_ticks"] == _proc_start_ticks(survivor.pid)
        assert ReplyDispatcher.finished_runs(since=0) == []
    finally:
        _kill(survivor)


def test_legacy_active_runs_table_is_migrated(tmp_path):
    """B82 以前の active_runs（start_ticks 列なし）は自動マイグレーションされ、行は読める。"""
    db = str(tmp_path / "legacy.db")
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE active_runs (thread_id TEXT PRIMARY KEY, pid INTEGER NOT NULL, "
        "started_at REAL NOT NULL, agent TEXT, log_path TEXT, cwd TEXT)"
    )
    con.execute(
        "INSERT INTO active_runs (thread_id, pid, started_at, agent, log_path, cwd) "
        "VALUES ('hermes:x', 4242, 100.0, 'hermes', '/tmp/x.log', '/tmp')"
    )
    con.commit()
    con.close()

    store = StateStore(db)
    row = store.get_active_run("hermes:x")
    assert row is not None and row["start_ticks"] is None
    with sqlite3.connect(db) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(active_runs)")]
    assert "start_ticks" in cols


def test_dispatch_persists_start_ticks(client, tmp_path, monkeypatch):
    """dispatch は active_runs に起動時刻を残し、次の起動で同一性を検証できる。"""
    fake = tmp_path / "fake-hermes.sh"
    fake.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake))

    tid = "hermes:h1"
    pid = ReplyDispatcher.dispatch(_thread(tid), "hello")
    try:
        store = _store()
        row = store.get_active_run(tid, pid)
        assert row is not None
        assert row["start_ticks"] == _proc_start_ticks(pid)
        assert row["start_ticks"] is not None
        # 再起動相当: 同じ行から adopt できる
        _clear_memory()
        assert [r["thread_id"] for r in _boot(store)] == [tid]
        assert ReplyDispatcher.finished_runs(since=0) == []
    finally:
        proc = ReplyDispatcher._active_procs.get(tid)
        if proc is not None and proc.poll() is None:
            proc.kill()
        try:
            os.kill(pid, 9)
        except OSError:
            pass
