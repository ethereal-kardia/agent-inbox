"""B79: rewind が実行中 run と競合して切り詰めを書き戻されるのを固定する。

B71 で cancel は「シグナルを送るだけ」になったため、`POST /threads/{id}/rewind` が
シグナル直後にセッションDBを切り詰めても、まだ生きている CLI がターン末尾の
メッセージを書き戻していた（実測: 200 removed_count=1 の 1 秒後に assistant
メッセージが復活）。rewind はプロセスの実終了を待ち、猶予内に終わらなければ
DB を触らず 409 を返す。
"""

import os
import sqlite3
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402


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


def _write_fake_hermes(tmp_path, hermes_db, ignore_term_seconds: float, late_text: str = "LATE-TURN-MESSAGE"):
    """TERM を無視して `ignore_term_seconds` 秒粘り、その間にメッセージを書き込む偽 hermes。

    実 CLI も「ターン完了時に assistant メッセージを書く」ので、shutdown 中に
    書き込みが起きる状況を再現する。
    """
    fake = tmp_path / f"fake_hermes_{ignore_term_seconds}.sh"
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
        "PY\n".format(sec=ignore_term_seconds, db=str(hermes_db), text=late_text)
    )
    fake.chmod(0o755)
    return str(fake)


def _ensure_rewind_count(hermes_db):
    """test_bridge のフィクスチャは縮小スキーマなので、実 Hermes が持つ列を足す。"""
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


def test_rewind_waits_for_the_run_to_exit(client, tmp_path, monkeypatch):
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    monkeypatch.setenv(
        "HERMES_BIN", _write_fake_hermes(tmp_path, hermes_db, ignore_term_seconds=2)
    )
    headers = _get_auth_headers(client)

    res = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "work"})
    assert res.status_code == 202, res.text

    t0 = time.time()
    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    elapsed = time.time() - t0

    assert rw.status_code == 200, rw.text
    # シグナル直後ではなく、プロセスが死ぬまで待っている
    assert elapsed >= 1.5, elapsed
    assert rw.json()["removed_count"] >= 1
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is False
    # 切り詰め後に書き戻されていない（ターン末尾のメッセージが復活しない）
    assert _active_messages(hermes_db) == ["Check server"]


def test_rewind_refuses_when_the_run_survives_the_wait(client, tmp_path, monkeypatch):
    hermes_db = os.environ["HERMES_STATE_DB"]
    monkeypatch.setenv(
        "HERMES_BIN", _write_fake_hermes(tmp_path, hermes_db, ignore_term_seconds=8)
    )
    monkeypatch.setenv("AGENT_INBOX_REWIND_WAIT_SEC", "0.3")
    headers = _get_auth_headers(client)

    res = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "work"})
    assert res.status_code == 202, res.text

    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    assert rw.status_code == 409, rw.text
    assert "still running" in rw.json()["detail"]
    # DB は触らない（fail-closed）
    assert _active_messages(hermes_db) == ["Check server", "Server is OK"]
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is True


def test_rewind_on_idle_thread_stays_immediate(client):
    _ensure_rewind_count(os.environ["HERMES_STATE_DB"])
    headers = _get_auth_headers(client)
    t0 = time.time()
    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    assert rw.status_code == 200, rw.text
    assert time.time() - t0 < 1.0
    # 排他で id>1 の assistant 1件だけが落ちる（id=1 は active のまま）
    assert rw.json()["removed_count"] == 1


def test_wait_until_stopped_waits_for_registered_proc(client, tmp_path, monkeypatch):
    monkeypatch.setenv(
        "HERMES_BIN", _write_fake_hermes(tmp_path, os.environ["HERMES_STATE_DB"], ignore_term_seconds=2)
    )
    headers = _get_auth_headers(client)
    assert (
        client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "work"}).status_code
        == 202
    )
    # 猶予 0.2s では終わらない
    assert ReplyDispatcher.wait_until_stopped("hermes:h1", timeout=0.2) is False
    assert ReplyDispatcher.is_running("hermes:h1") is True
    # 十分な猶予なら終了を観測して True
    assert ReplyDispatcher.wait_until_stopped("hermes:h1", timeout=6.0) is True
    assert ReplyDispatcher.is_running("hermes:h1") is False
