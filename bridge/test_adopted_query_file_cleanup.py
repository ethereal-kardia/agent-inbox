"""継続モード B202 (bridge/セキュリティ): bridge 再起動後の一時クエリファイルが残る。

`ReplyDispatcher.dispatch()` は hermes/opencode のメッセージ本文を一時ファイル
（`agent_inbox_reply_*.txt`）へ書いて CLI に渡し、通常は reaper が終了時に削除する。
しかし bridge が再起動（クラッシュ・systemctl restart）すると reaper は居なくなり、
引き継いだ adopted run が終了しても一時ファイルは誰にも消されない。さらに dispatch は
active_runs に query_file を保存していなかったため、再起動後のプロセスはパスすら知らない。
結果として本文入りのファイルが /tmp に永久に残る（実測: 本機 /tmp に 19 個・うち
agent_inbox_reply_* 12 個 / agent_inbox_new_* 6 個が残存、最大 1288 バイト）。

修正: dispatch でも query_file を永続化し、adopted run の終了記録と、対応付け前に
終了した作成 run の回収経路で削除する。削除は `agent_inbox_` で始まる `.txt` のみに限定。
"""

import glob
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, _pid_alive  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


def _reset_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        ReplyDispatcher._cancelling_pid.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        ReplyDispatcher._adopted_exit_recorded.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_claimed.clear()
    ReplyDispatcher._store = None


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    _reset_memory()
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    monkeypatch.setenv("HERMES_BIN", str(tmp_path / "missing_hermes_bin"))
    yield
    time.sleep(0.05)
    _reset_memory()


def _temp_dir(tmp_path, monkeypatch):
    d = tmp_path / "tmpfiles"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def _fake_sleep_bin(tmp_path, name: str = "hermes") -> str:
    path = tmp_path / f"fake_{name}.sh"
    path.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _thread(thread_id: str = "hermes:qf1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-16T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass


def test_dispatch_persists_query_file_for_restart_cleanup(tmp_path, monkeypatch):
    """dispatch の一時ファイルは再起動後にも消せるよう active_runs へパスを残す。"""
    temp_dir = _temp_dir(tmp_path, monkeypatch)
    monkeypatch.setenv("HERMES_BIN", _fake_sleep_bin(tmp_path))
    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    ReplyDispatcher.attach_store(store)

    thread = _thread("hermes:qf1")
    pid = ReplyDispatcher.dispatch(thread, "SECRET dispatch prompt")
    try:
        row = store.get_active_run(thread.id, pid)
        assert row is not None
        query_file = row.get("query_file")
        assert query_file, "dispatch must persist query_file for restart cleanup"
        assert os.path.isfile(query_file)
        with open(query_file, encoding="utf-8") as f:
            assert "SECRET dispatch prompt" in f.read()
    finally:
        _kill_group(pid)
        _wait_until(lambda: store.get_active_run(thread.id, pid) is None)
    assert _wait_until(
        lambda: glob.glob(os.path.join(str(temp_dir), "agent_inbox_reply_*")) == []
    )


def test_adopted_exit_removes_persisted_query_file(tmp_path, monkeypatch):
    """再起動で引き継いだ(adopted) run の終了時に一時クエリファイルを削除する。"""
    temp_dir = _temp_dir(tmp_path, monkeypatch)
    qf = temp_dir / "agent_inbox_reply_deadbeef.txt"
    qf.write_text("SECRET adopted prompt", encoding="utf-8")
    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    ReplyDispatcher.attach_store(store)
    survivor = subprocess.Popen(["sleep", "30"])
    try:
        store.set_active_run(
            "hermes:qf2",
            survivor.pid,
            time.time() - 5,
            agent="hermes",
            log_path=str(tmp_path / "logs" / "x.log"),
            cwd="/tmp",
            query_file=str(qf),
        )
        ReplyDispatcher.record_adopted_exit("hermes:qf2", survivor.pid)
        assert not qf.exists(), "adopted run query_file must be removed on exit"
        assert store.get_active_run("hermes:qf2", survivor.pid) is None
    finally:
        _kill_group(survivor.pid)
        survivor.wait(timeout=5)


def test_cleanup_does_not_delete_unexpected_path(tmp_path, monkeypatch):
    """active_runs の query_file が任意パスでも、想定外のファイルは消さない。"""
    temp_dir = _temp_dir(tmp_path, monkeypatch)
    victim = temp_dir / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    ReplyDispatcher.attach_store(store)
    survivor = subprocess.Popen(["sleep", "30"])
    try:
        store.set_active_run(
            "hermes:qf3",
            survivor.pid,
            time.time() - 5,
            agent="hermes",
            log_path=str(tmp_path / "logs" / "x.log"),
            cwd="/tmp",
            query_file=str(victim),
        )
        ReplyDispatcher.record_adopted_exit("hermes:qf3", survivor.pid)
        assert victim.exists(), "cleanup must only remove agent_inbox_ temp query files"
    finally:
        _kill_group(survivor.pid)
        survivor.wait(timeout=5)


def test_dead_created_run_cleanup_on_boot(tmp_path, monkeypatch):
    """停止中に終わった作成 run の仮行回収で一時クエリファイルも消す。"""
    temp_dir = _temp_dir(tmp_path, monkeypatch)
    qf = temp_dir / "agent_inbox_new_deadbeef.txt"
    qf.write_text("SECRET new prompt", encoding="utf-8")
    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    ReplyDispatcher.attach_store(store)
    dead = subprocess.Popen(["true"])
    dead.wait(timeout=5)
    assert not _pid_alive(dead.pid)
    store.set_active_run(
        f"created:{dead.pid}",
        dead.pid,
        time.time() - 5,
        agent="hermes",
        log_path=str(tmp_path / "logs" / "new.log"),
        cwd="/tmp",
        query_file=str(qf),
    )
    ReplyDispatcher.adopt_persisted_runs(store)
    assert not qf.exists(), "recovered dead created run must remove its query_file"
    assert store.list_active_runs() == []


def test_dead_bound_created_run_cleanup(tmp_path, monkeypatch):
    """対応付け直前に終了した作成 run の確定経路でも一時クエリファイルを消す。"""
    temp_dir = _temp_dir(tmp_path, monkeypatch)
    qf = temp_dir / "agent_inbox_new_cafebabe.txt"
    qf.write_text("SECRET bound prompt", encoding="utf-8")
    dead = subprocess.Popen(["true"])
    dead.wait(timeout=5)
    rec = {
        "pid": dead.pid,
        "proc": dead,
        "agent": "hermes",
        "cwd": "/tmp",
        "started_at": time.time() - 5,
        "log_path": str(tmp_path / "logs" / "new.log"),
        "query_file": str(qf),
        "thread_id": None,
        "exited_at": time.time(),
        "exit_code": 0,
    }
    ReplyDispatcher._bind_created_run(rec, _thread("hermes:qf5"))
    assert not qf.exists(), "dead bound created run must remove its query_file"
