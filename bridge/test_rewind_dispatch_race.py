"""B120: rewind の「キュー残あり」ガードが一発判定で、cancel 待ちの間に始まった run と競合する。

`POST /threads/{id}/rewind` は cancel の前に `RunQueue.count()` を1回見るだけだった。
ところが rewind は「シグナル送信 → 実終了待ち（最大 CANCEL_KILL_GRACE+3 秒）」の間
ブロックするので、その窓に積まれた指示（または /reply）は reaper が run 終了時に
自動 dispatch する。結果:

- 待ち中に積んだキュー項目が走り、そのターンごと切り詰められる（ユーザーの指示が消える）
- 待ちが「キャンセルした run の終了」ではなく「後から始まった run の終了」で満たされ、
  DB を触った直後にその CLI が書き戻す（B79 で塞いだはずの競合が再発する）

修正は「rewind 中はそのスレッドの新規 dispatch を保留する」ガード（RunQueue の hold）。
ここでは実プロセス（TERM を無視する偽 hermes）で再現/固定する。
"""

import os
import sqlite3
import threading
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    RunQueue,
    ThreadAlreadyRunningError,
)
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


def _write_fake_hermes(tmp_path, hermes_db, seconds: float = 1.0, text: str = "LATE-TURN-MESSAGE"):
    """TERM を無視して `seconds` 秒粘り、最後に assistant メッセージを書く偽 hermes。"""
    fake = tmp_path / f"fake_hermes_{seconds}_{text}.sh"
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


def test_queue_item_added_during_cancel_wait_is_not_truncated(client, tmp_path, monkeypatch):
    """cancel 待ちの間に積んだキュー項目が走っても、切り詰めで消えない（409）。"""
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    monkeypatch.setenv("HERMES_BIN", _write_fake_hermes(tmp_path, hermes_db, seconds=1.2))
    headers = _get_auth_headers(client)

    assert (
        client.post(
            "/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "work"}
        ).status_code
        == 202
    )
    assert _wait_until(lambda: ReplyDispatcher.is_running("hermes:h1"))

    # rewind のガード（cancel 前の count チェック）を通過した後に積まれる状況を再現する。
    timer = threading.Timer(0.4, lambda: RunQueue.enqueue(_thread(), "queued after guard"))
    timer.start()
    try:
        rw = client.post(
            "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
        )
    finally:
        timer.join()

    # 修正前: 200 で切り詰められ、走ったキュー項目のターンが消えた（removed_count=3）。
    # 修正後: 409 で DB を触らない。
    assert rw.status_code == 409, rw.text
    assert "queued" in rw.json()["detail"].lower(), rw.text

    # 積まれた指示は失われず、そのまま実行される（N2: 静かに止めない）
    assert _wait_until(lambda: RunQueue.count("hermes:h1") == 0)
    assert _wait_until(lambda: not ReplyDispatcher.is_running("hermes:h1"))

    # 切り詰めが起きていない = キュー項目の run が書いたターンが残っている
    remaining = _active_messages(hermes_db)
    assert "Server is OK" in remaining, remaining
    assert remaining.count("LATE-TURN-MESSAGE") >= 1, remaining


def test_hold_blocks_pump_and_dispatch_until_released():
    """hold 中は pump がキュー項目を dispatch せず、/reply 相当（dispatch_now）も拒否される。"""
    thread = _thread()
    calls = []
    original_dispatch = ReplyDispatcher.dispatch
    try:
        ReplyDispatcher.dispatch = classmethod(
            lambda cls, t, m: calls.append((t.id, m)) or 4242
        )
        RunQueue.enqueue(thread, "held item")
        RunQueue.hold_dispatch(thread.id)
        assert RunQueue.pump(thread) is None
        assert RunQueue.count(thread.id) == 1
        with pytest.raises(ThreadAlreadyRunningError):
            RunQueue.dispatch_now(thread, "direct reply")
        assert calls == []

        RunQueue.release_dispatch(thread.id)
        assert RunQueue.is_held(thread.id) is False
        assert RunQueue.pump(thread) == 4242
        assert RunQueue.count(thread.id) == 0
        assert calls == [(thread.id, "held item")]
    finally:
        ReplyDispatcher.dispatch = original_dispatch
        RunQueue.reset()


def test_hold_does_not_leak_through_reset():
    """bridge 再起動相当（reset）で保留は消える（詰まったままにならない）。"""
    RunQueue.hold_dispatch("hermes:h1")
    assert RunQueue.is_held("hermes:h1") is True
    RunQueue.reset()
    assert RunQueue.is_held("hermes:h1") is False

