"""B74: bridge 再起動を跨いだ(adopted) run の終了が完了通知に残ることを固定する。

バグ（実測）: bridge を再起動して引き継いだ run が終わっても、reaper が居ないため
`_last_runs` / `finished_runs` / `finished_run_history` のどこにも記録が残らず、
`GET /api/v1/runs?finished_only=true&since=t0` が 0 件 → スマホの完了通知(N1)が
その run について永久に落ちていた（active_runs の行も孤児として残った）。
修正後は watcher が pid の終了を観測した時点で「終了 run」として記録する。
"""

import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app  # noqa: E402

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(scope="function")
def client(tmp_path, monkeypatch):
    # 実DB・実バイナリに触れない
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
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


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


def _spawn_survivor(seconds: float = 60.0) -> subprocess.Popen:
    return subprocess.Popen(["sleep", str(seconds)])


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _boot_adopted(store: StateStore) -> list:
    """新 bridge の boot 相当: 永続行から adopt し、終了監視を張る。"""
    ReplyDispatcher.attach_store(store)
    adopted = ReplyDispatcher.adopt_persisted_runs(store)
    for row in ReplyDispatcher.adopted_runs():
        ReplyDispatcher.watch_adopted_run(row["thread_id"], row["pid"])
    return adopted


def test_adopted_run_exit_becomes_finished_run_and_notification(client):
    """adopted run の終了が finished_only 差分APIに載る（通知が落ちない）。"""
    store = _store()
    owner = _spawn_survivor()
    t0 = time.time()
    try:
        store.set_active_run(
            "hermes:h1",
            owner.pid,
            t0 - 5,
            agent="hermes",
            log_path="/tmp/agent-inbox-replies/hermes_h1.log",
            cwd="/tmp/ws",
        )
        assert _boot_adopted(store) and ReplyDispatcher._adopted_watchers.get("hermes:h1") == owner.pid

        owner.kill()
        owner.wait(timeout=5)
        assert _wait_until(lambda: ReplyDispatcher.finished_runs(since=t0))

        headers = _auth_headers(client)
        r = client.get("/api/v1/runs?finished_only=true&since=%f" % t0, headers=headers)
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        run = body["runs"][0]
        assert run["thread_id"] == "hermes:h1"
        assert run["agent"] == "hermes"
        assert run["running"] is False
        assert run["exit_code"] is None  # spawn していないので推測しない
        assert run["workspace"] == "/tmp/ws"
        # 永続側も残る（次の再起動の通知根拠）
        assert [x["thread_id"] for x in store.list_finished_runs()] == ["hermes:h1"]
        assert len(store.list_finished_run_history()) == 1
        # active_runs の孤児が残らない
        assert store.list_active_runs() == []
        # 周期的な is_running() でも二重記録しない
        assert ReplyDispatcher.is_running("hermes:h1") is False
        assert len(store.list_finished_run_history()) == 1
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_boot_watcher_keeps_late_on_exit_for_queue(monkeypatch):
    """boot 時に on_exit 無しで張った watcher でも、後から来た on_exit（キュー継続）が呼ばれる。"""
    tid = "hermes:h1"
    owner = _spawn_survivor()
    calls = []
    try:
        monkeypatch.setattr(
            ReplyDispatcher,
            "dispatch",
            classmethod(lambda cls, t, m: calls.append((t.id, m)) or 4242),
        )
        ReplyDispatcher._adopted[tid] = owner.pid
        # boot: on_exit 無し
        ReplyDispatcher.watch_adopted_run(tid, owner.pid)
        # 後からキュー用の on_exit が来る（B72 の経路）
        thread = _thread(tid)
        RunQueue.enqueue(thread, "after-restart")
        assert RunQueue.pump(thread) is None
        owner.kill()
        owner.wait(timeout=5)
        assert _wait_until(lambda: calls == [(tid, "after-restart")]), calls
        assert _wait_until(lambda: RunQueue.count(tid) == 0)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_dispatch_persists_run_metadata_for_adoption(client, tmp_path, monkeypatch):
    """dispatch は active_runs に agent/log_path/cwd を残し、adopted 記録に引き継がれる。"""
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
        assert row["agent"] == "hermes"
        assert row["log_path"].endswith("hermes_h1.log")
        assert row["cwd"] == os.path.expanduser("~")

        record = ReplyDispatcher.record_adopted_exit(tid, pid)
        assert record is not None
        assert record.agent == "hermes"
        assert record.log_path == row["log_path"]
        assert record.cwd == row["cwd"]
        assert record.started_at == pytest.approx(row["started_at"])
        assert record.finished_at is not None
        assert store.get_active_run(tid, pid) is None
    finally:
        proc = ReplyDispatcher._active_procs.get(tid)
        if proc is not None and proc.poll() is None:
            proc.kill()
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def test_record_adopted_exit_does_not_overwrite_newer_run(client):
    """既により新しい終了 run がある場合、遅れて届いた adopted 記録で上書きしない。"""
    store = _store()
    # 時計ずれ等で adopted の記録時刻より「新しい」終了 run。
    # テストが負荷で遅延しても record_adopted_exit の now が追い越さないよう余裕を大きく取る
    # （+5 秒だと高負荷時にフレークした: 2026-12-15 全件実行で1回失敗・単体では常に成功）。
    newer_at = time.time() + 3600
    store.set_finished_run(
        thread_id="hermes:h1",
        agent="hermes",
        pid=9999,
        started_at=newer_at - 3,
        finished_at=newer_at,
        exit_code=0,
        log_path="/tmp/newer.log",
        cwd="/tmp",
    )
    ReplyDispatcher.attach_store(store)
    assert ReplyDispatcher.record_adopted_exit("hermes:h1", 4242) is None
    status = ReplyDispatcher.run_status("hermes:h1")
    assert status["pid"] == 9999
    assert status["exit_code"] == 0
    assert len(store.list_finished_run_history()) == 0


def test_record_adopted_exit_is_idempotent(client):
    """同じ adopted run の終了記録を二度呼んでも履歴は増えない。"""
    store = _store()
    store.set_active_run("hermes:h1", 4242, time.time() - 2, agent="hermes", log_path="/tmp/x.log", cwd="/tmp")
    ReplyDispatcher.attach_store(store)
    first = ReplyDispatcher.record_adopted_exit("hermes:h1", 4242)
    second = ReplyDispatcher.record_adopted_exit("hermes:h1", 4242)
    assert first is not None
    assert second is None
    assert len(store.list_finished_run_history()) == 1
    assert store.list_active_runs() == []
