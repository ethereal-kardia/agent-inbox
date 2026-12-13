"""B84: 実行中キューに項目が残っているスレッドの rewind は 409 で拒否する。

B79 で rewind は「run の実終了を待ってから切り詰める」ようになったが、待つ相手は
`is_running` が false になるまで。実行中キュー（N2）に項目があると、reaper が
run 終了直後に次を自動 dispatch するため、
  - wait が「キャンセルした run」ではなく「積まれていた次の指示」を待ってしまい、
    その run まで走らせたうえで出力ごと切り詰める（実測: 200 が 2.11 秒後に返り
    removed_count=3。積んだ指示は実行され、結果は消える）
  - 長い指示を積んでいると 8 秒待たされた末に "still running" という誤った理由で 409
になる。rewind はセッションを破壊する操作なので、キューの有無を先に確認して
fail-closed（409・キューも run も触らない）にする。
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


def _fake_hermes(tmp_path, name, hermes_db, seconds, text):
    fake = tmp_path / name
    fake.write_text(
        "#!/bin/bash\n"
        "trap '' TERM\n"
        "sleep {sec}\n"
        "python3 - <<'PY'\n"
        "import sqlite3, time\n"
        "c = sqlite3.connect({db!r})\n"
        "c.execute(\"INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) \"\n"
        "    \"VALUES ('h1','assistant',{text!r},NULL,?,1)\", (time.time(),))\n"
        "c.commit(); c.close()\n"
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


def test_rewind_is_refused_while_a_queued_item_waits(client, tmp_path, monkeypatch):
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    headers = _get_auth_headers(client)

    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path, "m1.sh", hermes_db, 1.5, "M1-TURN"))
    assert (
        client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "m1"}).status_code
        == 202
    )
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path, "m2.sh", hermes_db, 0.3, "M2-QUEUED-TURN"))
    q = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "m2"})
    assert q.status_code == 202, q.text
    assert q.json()["status"] == "queued"

    t0 = time.time()
    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    elapsed = time.time() - t0

    # 走っている run の終了を待たずに即 409（待つ相手がキュー項目にすり替わらない）
    assert rw.status_code == 409, rw.text
    assert "queued" in rw.json()["detail"]
    assert elapsed < 1.0, elapsed
    # cancel していないので run は生きており、DB も触っていない
    assert ReplyDispatcher.is_running("hermes:h1") is True
    assert _active_messages(hermes_db) == ["Check server", "Server is OK"]
    assert client.get("/api/v1/threads/hermes:h1/queue", headers=headers).json()["total"] == 1

    # 積んだ指示は捨てられていない: 両方のターンが走って書き込まれる
    time.sleep(3.5)
    messages = _active_messages(hermes_db)
    assert "M1-TURN" in messages
    assert "M2-QUEUED-TURN" in messages
    assert client.get("/api/v1/threads/hermes:h1/queue", headers=headers).json()["total"] == 0


def test_rewind_is_refused_while_queue_has_items_even_when_idle(client, tmp_path):
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    headers = _get_auth_headers(client)

    # idle でもキューの行が残っている（起動失敗の直後など）なら rewind は拒否する。
    # ここでは API を介さず RunQueue に直接積んで、その状態を作る。
    import agent_inbox_bridge.main as main_module

    summary = getattr(main_module, "_find_thread")("hermes:h1")
    assert summary is not None
    RunQueue.enqueue(summary, "pending instruction")
    assert RunQueue.count("hermes:h1") == 1

    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    assert rw.status_code == 409, rw.text
    assert _active_messages(hermes_db) == ["Check server", "Server is OK"]
    assert RunQueue.count("hermes:h1") == 1


def test_rewind_still_allowed_when_queue_is_empty(client, tmp_path, monkeypatch):
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path, "solo.sh", hermes_db, 1.0, "SOLO-TURN"))
    headers = _get_auth_headers(client)

    assert (
        client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "work"}).status_code
        == 202
    )
    assert RunQueue.count("hermes:h1") == 0
    t0 = time.time()
    rw = client.post(
        "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "1"}
    )
    elapsed = time.time() - t0
    assert rw.status_code == 200, rw.text
    assert elapsed >= 0.9, elapsed  # B79: run の終了は待つ
    assert _active_messages(hermes_db) == ["Check server"]
