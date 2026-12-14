"""B103: 実行中でないスレッドへの cancel が hermes の共有 state.db を書き換えないこと。

`ReplyDispatcher.cancel()` は最後に無条件で `HermesAdapter.mark_idle()` を呼び、
`UPDATE sessions SET ended_at = COALESCE(ended_at, now)` を実行していた。つまり
「止める相手が居ない」cancel（既に終了済み・追跡を失った run・誤タップ）でも
hermes のセッション行に ended_at が刻まれ、
  - セッションの終了時刻が「タップした時刻」になる（COALESCE なので後から本当に
    実行中 run を cancel しても値が更新されない＝誤った時刻が固定される）
  - hermes 側ではその行が「終了済み」扱いになり、sessions archive/prune の対象
    （ended_at IS NOT NULL）へ繰り上がる
という副作用があった（隔離 :8766 で実測）。

cancel が実際にシグナルを送った時だけ mark_idle する（＝何もしなかったタップで
共有DBを汚さない）ことを固定する。
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

SID = "idle103sid"


def _hermes_db() -> str:
    return os.environ["HERMES_STATE_DB"]


def _seed_open_session(sid: str = SID) -> None:
    """ended_at が NULL（＝hermes から見て「開いている」）セッションを1つ足す。"""
    conn = sqlite3.connect(_hermes_db())
    try:
        now = time.time() - 30
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, None, "Idle Task", "/tmp", now, now - 10, None, 2, None, 0, 0, 0, "idle"),
        )
        conn.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (sid, "user", "hello", None, now, 1),
        )
        conn.commit()
    finally:
        conn.close()


def _ended_at(sid: str = SID):
    conn = sqlite3.connect(_hermes_db())
    try:
        row = conn.execute(
            "SELECT ended_at FROM sessions WHERE id = ?", (sid,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _wait_running(client, headers, thread_id: str, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers)
        if r.status_code == 200 and r.json().get("running"):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def fake_hermes(tmp_path, monkeypatch):
    """argv を記録して眠るだけの偽 hermes（実CLIも実モデルも使わない）。"""
    script = tmp_path / "fake_hermes.sh"
    script.write_text(
        "#!/bin/bash\n"
        f'echo "START $$ $*" >> {tmp_path}/fake.log\n'
        "sleep 30\n"
        f'echo "END $$" >> {tmp_path}/fake.log\n',
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    monkeypatch.setenv("HERMES_BIN", str(script))
    return script


def test_cancel_idle_thread_does_not_write_hermes_db(client):
    """止める相手が居ない cancel は hermes の ended_at を書かない。"""
    headers = _get_auth_headers(client)
    _seed_open_session()
    thread_id = f"hermes:{SID}"
    assert _ended_at() is None

    r = client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["cancelled"] is False
    assert body["status"] == "not_running"
    # 共有DBは無傷（誤タップで「終了済み」にしない）
    assert _ended_at() is None


def test_cancel_signalled_run_still_marks_session_idle(client, fake_hermes):
    """実際に走っている run を cancel した時は従来どおり ended_at を立てる。"""
    headers = _get_auth_headers(client)
    _seed_open_session()
    thread_id = f"hermes:{SID}"

    r = client.post(
        f"/api/v1/threads/{thread_id}/reply", json={"message": "run it"}, headers=headers
    )
    assert r.status_code == 202, r.text
    assert _wait_running(client, headers, thread_id)

    r = client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["cancelled"] is True
    # 実際に中断した時は従来どおり ended_at が立つ（status=idle の根拠）
    assert _ended_at() is not None


def test_cancel_after_run_finished_does_not_write_hermes_db(client, tmp_path, monkeypatch):
    """既に終了した run への cancel（誤タップ）も共有DBを書かない。"""
    script = tmp_path / "instant_hermes.sh"
    script.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    os.chmod(script, 0o755)
    monkeypatch.setenv("HERMES_BIN", str(script))

    headers = _get_auth_headers(client)
    _seed_open_session()
    thread_id = f"hermes:{SID}"

    r = client.post(
        f"/api/v1/threads/{thread_id}/reply", json={"message": "quick"}, headers=headers
    )
    assert r.status_code == 202, r.text

    deadline = time.time() + 5.0
    while time.time() < deadline:
        st = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
        if st.get("pid") and not st.get("running") and st.get("finished_at"):
            break
        time.sleep(0.05)

    r = client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["cancelled"] is False
    assert _ended_at() is None
