"""B154: rewind の「キュー残あり」ガードが pop 済み・spawn 中の dispatch と競合する。

B84/B120 で rewind は「キューに残っている指示」と「cancel 待ちの間に積まれた指示」を
止めたが、ガードは `RunQueue.count()` をスレッドロックの外で読んでいた。pump は項目を
原子的に pop（count は 0 になる）してから dispatch（Popen 登録まで）を行うため、
その窓に入った rewind は「キュー空・実行中 proc なし」と判断し、
  - hold を立てる（pop 済み項目には効かない）
  - cancel する相手がないのですぐ True
  - 待たずにセッションDBを切り詰めて 200
になり、その直後に始まった run が切り詰め後のセッションへ書き込む
（B79/B120 と同じ競合）。`/reply` の dispatch が spawn 中の窓でも同様。

修正は「キューが空であることを pump と同じスレッドロック内で確認してから hold を
立てる」こと。pump が先にロックを持っていれば、その dispatch が proc を登録し終わる
まで待ってから cancel 対象にできる。
"""

import os
import sqlite3
import threading
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_dispatch():
    RunQueue.reset()
    yield
    for thread_id in list(ReplyDispatcher._active_procs):
        proc = ReplyDispatcher._active_procs.pop(thread_id)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), 9)
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    RunQueue.reset()


def _write_fake_hermes(tmp_path, hermes_db, seconds: float = 1.2, text: str = "LATE-TURN-MESSAGE"):
    """TERM を無視して `seconds` 秒粘り、最後に assistant メッセージを書く偽 hermes。"""
    fake = tmp_path / f"fake_hermes_inflight_{seconds}.sh"
    fake.write_text(
        "#!/bin/bash\n"
        "trap '' TERM\n"
        "sleep {sec}\n"
        "python3 - <<'PY'\n"
        "import sqlite3, time\n"
        "c = sqlite3.connect({db!r})\n"
        "c.execute(\n"
        "    \"INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) \"\n"
        "    \"VALUES ('h1','assistant',{text!r},NULL,?,1)\",\n"
        "    (time.time(),),\n"
        ")\n"
        "c.commit()\n"
        "c.close()\n"
        "PY\n".format(sec=seconds, db=str(hermes_db), text=text)
    )
    fake.chmod(0o755)
    return str(fake)


def _ensure_rewind_count(hermes_db):
    con = sqlite3.connect(str(hermes_db))
    try:
        con.execute("ALTER TABLE sessions ADD COLUMN rewind_count INTEGER")
        con.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        con.close()


def _active_messages(hermes_db):
    con = sqlite3.connect(str(hermes_db))
    try:
        return [
            row[0]
            for row in con.execute(
                "SELECT content FROM messages WHERE session_id='h1' AND active=1 ORDER BY id"
            )
        ]
    finally:
        con.close()


def _thread() -> ThreadSummary:
    return ThreadSummary(
        id="hermes:h1",
        agent="hermes",
        external_id="h1",
        title="Hermes Task",
        snippet="Server is OK",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=2,
        exec_policy="yolo",
    )


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_rewind_waits_for_inflight_queue_dispatch(client, tmp_path, monkeypatch):
    """キュー項目を pop 済みで spawn 中の dispatch に rewind が割り込まない。"""
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    monkeypatch.setenv("HERMES_BIN", _write_fake_hermes(tmp_path, hermes_db, seconds=1.2))
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    headers = _get_auth_headers(client)

    original_dispatch = ReplyDispatcher.dispatch
    popped = threading.Event()
    release = threading.Event()

    def slow_dispatch(cls, thread, message):
        # pump はこの呼び出しの前に項目を pop 済み（count==0）でスレッドロックを保持している
        popped.set()
        release.wait(timeout=5.0)
        return original_dispatch(thread, message)

    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(slow_dispatch))

    thread = _thread()
    RunQueue.enqueue(thread, "queued instruction")
    pump_thread = threading.Thread(target=lambda: RunQueue.pump(thread), daemon=True)
    pump_thread.start()
    assert popped.wait(timeout=5.0)
    assert RunQueue.count("hermes:h1") == 0

    # rewind の開始後に spawn の続きを再開させる
    timer = threading.Timer(0.3, release.set)
    timer.start()
    try:
        t0 = time.time()
        rw = client.post(
            "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
        )
        elapsed = time.time() - t0
    finally:
        timer.join()
        release.set()
        pump_thread.join(timeout=5.0)

    assert rw.status_code == 200, rw.text
    # 修正前: 即 200（<0.1s）で切り詰め、その後 spawn した偽 hermes が LATE-TURN を書く。
    # 修正後: spawn 完了（proc 登録）を待ち、cancel → 実終了を待ってから切り詰める。
    assert elapsed >= 0.25, elapsed
    time.sleep(1.6)
    remaining = _active_messages(hermes_db)
    assert "LATE-TURN-MESSAGE" not in remaining, remaining
    assert _wait_until(lambda: not ReplyDispatcher.is_running("hermes:h1"))


def test_rewind_waits_for_inflight_reply_dispatch(client, tmp_path, monkeypatch):
    """`/reply` が spawn 中の窓でも rewind が切り詰めを先に完了しない。"""
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    monkeypatch.setenv("HERMES_BIN", _write_fake_hermes(tmp_path, hermes_db, seconds=1.2))
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    headers = _get_auth_headers(client)

    original_dispatch = ReplyDispatcher.dispatch
    entered = threading.Event()
    release = threading.Event()

    def slow_dispatch(cls, thread, message):
        entered.set()
        release.wait(timeout=5.0)
        return original_dispatch(thread, message)

    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(slow_dispatch))

    thread = _thread()
    reply_thread = threading.Thread(
        target=lambda: RunQueue.dispatch_now(thread, "direct reply"), daemon=True
    )
    reply_thread.start()
    assert entered.wait(timeout=5.0)

    timer = threading.Timer(0.3, release.set)
    timer.start()
    try:
        t0 = time.time()
        rw = client.post(
            "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
        )
        elapsed = time.time() - t0
    finally:
        timer.join()
        release.set()
        reply_thread.join(timeout=5.0)

    assert rw.status_code == 200, rw.text
    assert elapsed >= 0.25, elapsed
    time.sleep(1.6)
    remaining = _active_messages(hermes_db)
    assert "LATE-TURN-MESSAGE" not in remaining, remaining
    assert _wait_until(lambda: not ReplyDispatcher.is_running("hermes:h1"))


def test_queue_guard_is_atomic_with_thread_lock(client):
    """キュー残の確認と hold が同じスレッドロック内で行われ、in-flight dispatch を待つ。"""
    _ensure_rewind_count(os.environ["HERMES_STATE_DB"])
    thread = _thread()
    RunQueue.enqueue(thread, "pending")
    # 残っていれば hold を立てずに False（従来の 409 経路と同じ）
    assert RunQueue.hold_if_idle(thread.id) is False
    assert RunQueue.is_held(thread.id) is False

    RunQueue.remove(thread.id, RunQueue.items(thread.id)[0]["id"])
    # 空なら hold を立てて True
    assert RunQueue.hold_if_idle(thread.id) is True
    assert RunQueue.is_held(thread.id) is True
    # hold 中に積んでも guard は False（dispatch は保留されたまま）
    RunQueue.enqueue(thread, "later")
    assert RunQueue.hold_if_idle(thread.id) is False
    RunQueue.release_dispatch(thread.id)
    RunQueue.reset()
