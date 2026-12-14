"""B111: bridge 再起動で「作成 run（初回プロンプト）」の追跡が丸ごと消える。

バグ（実測 / probe64_restart_created.py）:
  `POST /threads` の初回 run は `_created_runs`（メモリ）にしか登録されていなかった。
  CLI は起動直後にセッション行を書くので、bridge が再起動すると
    - 一覧にはスレッドが「running」で現れるのに `/threads/{id}/run` は running=false
    - 実行中のスレッドへの `/reply` が 202 で通り、同じセッションへ2本目が載る
  （実測: 1本目と2本目が 4.99 秒間、同じ hermes セッションを同時に書いた）

修正: 対応付け前の作成 run を `active_runs` に仮ID `created:<pid>` で永続化し、
  起動時に復元して「開始以後に動いたスレッド」へ 1:1 で対応付ける（曖昧な時は
  一時クエリファイルのプロンプトと初回ユーザーメッセージの完全一致で絞る）。
  対応付いたら仮行はスレッドIDの本行へ移行する。
"""

import os
import subprocess
import sys
import time
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.adapters import to_iso_utc  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

FAKE_SOURCE = r'''
import os, sqlite3, sys, time
args = sys.argv[1:]
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
sid = "sess-" + (prompt.strip()[:20].replace(" ", "_") or "anon")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("START %s %d %f\n" % (sid, os.getpid(), time.time()))
if "--resume" not in args:
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, None, None, os.environ.get("HOME", "/tmp"), now, now, None, 1,
         None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt or "hi", None, now, 1),
    )
    con.commit()
    con.close()
time.sleep(float(os.environ.get("FAKE_SLEEP", "2.0")))
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("END %s %d %f\n" % (sid, os.getpid(), time.time()))
'''


@pytest.fixture(autouse=True)
def _clean(client, tmp_path, monkeypatch):  # noqa: F811 - client を先に初期化する
    _clear_memory()
    RunQueue.reset()
    store = _store()
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)
    fake_py = tmp_path / "fake_hermes.py"
    fake_py.write_text(FAKE_SOURCE, encoding="utf-8")
    fake_sh = tmp_path / "fake_hermes.sh"
    fake_sh.write_text(f'#!/usr/bin/env bash\nexec python3 {fake_py} "$@"\n', encoding="utf-8")
    fake_sh.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake_sh))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.setenv("FAKE_SLEEP", "2.0")
    yield tmp_path
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _auth_headers(client) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    jwt_token = client.post("/api/v1/pair/exchange", json={"pair_token": tok}).json()[
        "access_token"
    ]
    return {"Authorization": f"Bearer {jwt_token}"}


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _simulate_restart() -> StateStore:
    """bridge 再起動と同じ順序: メモリを捨てて DB から復元する。"""
    _clear_memory()
    RunQueue.reset()
    store = _store()
    ReplyDispatcher.attach_store(store)
    ReplyDispatcher.adopt_persisted_runs(store)
    RunQueue.attach(store)
    return store


def _threads(client, headers) -> dict:
    return {t["id"]: t for t in client.get("/api/v1/threads", headers=headers).json()["items"]}


def _create_only(client, headers, prompt: str = "") -> int:
    """一覧を引かずに作成 run を開始する（= 対応付け前の状態を作る）。"""
    # 同一テストDBを使い回すので、スレッドIDが衝突しないようプロンプトを一意にする
    text = prompt or f"restarted prompt {uuid.uuid4().hex[:8]}"
    resp = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": text}, headers=headers)
    assert resp.status_code == 202, resp.text
    return resp.json()["pid"]


def _new_thread_id(client, headers, known: set) -> str:
    found = {}

    def _poll() -> bool:
        for tid in _threads(client, headers):
            if tid not in known:
                found["tid"] = tid
                return True
        return False

    assert _wait_until(_poll), "created thread did not appear"
    return found["tid"]


def _open_created_run(client, headers):
    known = set(_threads(client, headers))
    pid = _create_only(client, headers)
    tid = _new_thread_id(client, headers, known)
    assert _wait_until(lambda: ReplyDispatcher.is_running(tid)), "created run is not tracked"
    return tid, pid


def _start_count(tmp_path) -> int:
    log = (tmp_path / "fake.log").read_text(encoding="utf-8") if (tmp_path / "fake.log").exists() else ""
    return sum(1 for line in log.splitlines() if line.startswith("START"))


def test_unbound_created_run_survives_restart_and_blocks_reply(client, tmp_path):
    """再起動を跨いだ初回 run は running のまま残り、/reply は 409 で弾かれる。"""
    headers = _auth_headers(client)
    known = set(_threads(client, headers))
    pid = _create_only(client, headers)
    # 一覧を引かないので、まだ対応付け前（仮ID）のまま
    rows = _store().list_active_runs()
    assert [r["thread_id"] for r in rows] == [f"created:{pid}"], rows
    assert rows[0]["query_file"], "query file path should be persisted for re-binding"

    store = _simulate_restart()
    # 再起動直後（一覧を引く前）は仮行のまま復元されている
    assert [r["thread_id"] for r in store.list_active_runs()] == [f"created:{pid}"]

    tid = _new_thread_id(client, headers, known)
    status = client.get(f"/api/v1/threads/{tid}/run", headers=headers).json()
    assert status["running"] is True and status["pid"] == pid, status
    resp = client.post(f"/api/v1/threads/{tid}/reply", json={"message": "second"}, headers=headers)
    assert resp.status_code == 409, resp.text
    assert _start_count(tmp_path) == 1, (tmp_path / "fake.log").read_text()

    # 仮行はスレッドIDの本行へ移行済み（仮行が残ると再起動のたびに幽霊 adopt になる）
    assert [r["thread_id"] for r in store.list_active_runs()] == [tid]


def test_recovered_created_run_records_completion_once(client, tmp_path):
    """復元した作成 run の終了は完了として1件だけ記録され、行は片付く。"""
    headers = _auth_headers(client)
    known = set(_threads(client, headers))
    pid = _create_only(client, headers)
    store = _simulate_restart()
    tid = _new_thread_id(client, headers, known)

    def _finished() -> bool:
        runs = client.get(
            "/api/v1/runs?finished_only=true&since=0", headers=headers
        ).json()["runs"]
        return any(r["pid"] == pid for r in runs)

    assert _wait_until(_finished, timeout=15.0), _store().list_finished_run_history(thread_id=tid)
    finished = client.get("/api/v1/runs?finished_only=true&since=0", headers=headers).json()["runs"]
    assert [r["pid"] for r in finished if r["thread_id"] == tid] == [pid]
    assert store.list_active_runs() == []


def test_dead_created_row_is_dropped_without_fake_notification(client):
    """再起動前に終わっていた作成 run は行だけ片付け、偽の thread_id を通知しない。"""
    headers = _auth_headers(client)
    dead = subprocess.Popen(["true"])
    dead.wait()
    store = _store()
    store.set_active_run(
        f"created:{dead.pid}", dead.pid, time.time() - 30, agent="hermes", log_path="/dev/null"
    )
    _simulate_restart()
    assert store.list_active_runs() == []
    assert ReplyDispatcher.finished_runs(since=0) == []


def test_ambiguous_candidates_are_narrowed_by_prompt(client, tmp_path):
    """復元した rec の候補が複数ある時、プロンプト完全一致のスレッドだけに結び付ける。"""
    import sqlite3

    hermes_db = os.environ["HERMES_STATE_DB"]
    now = time.time()
    con = sqlite3.connect(hermes_db)
    for sid, text in (("sess-other", "unrelated prompt"), ("sess-target", "target prompt")):
        con.execute(
            "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, None, None, "/tmp", now, now, None, 1, None, 0, 0, 0, "started"),
        )
        con.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
            "VALUES (?,?,?,?,?,?)",
            (sid, "user", text, None, now, 1),
        )
    con.commit()
    con.close()

    store = _store()
    prompt_file = tmp_path / "query.txt"
    prompt_file.write_text("target prompt", encoding="utf-8")
    store.set_active_run(
        f"created:{os.getpid()}",
        os.getpid(),
        now,
        agent="hermes",
        log_path=str(tmp_path / "new.log"),
        query_file=str(prompt_file),
    )
    ReplyDispatcher.adopt_persisted_runs(store)
    rec = ReplyDispatcher._created_runs[os.getpid()]
    assert rec.get("recovered") is True

    def _thread(sid: str) -> ThreadSummary:
        return ThreadSummary(
            id=f"hermes:{sid}",
            agent="hermes",
            external_id=sid,
            title="t",
            snippet="",
            status="running",
            workspace="",
            updated_at=to_iso_utc(time.time()),
            unread=False,
            starred=False,
            archived=False,
            labels=[],
            message_count=1,
        )

    other = _thread("sess-other")
    target = _thread("sess-target")
    try:
        ReplyDispatcher.bind_created_runs([other, target])
        assert ReplyDispatcher._created_pid_thread.get(os.getpid()) == target.id
        assert ReplyDispatcher.is_running(target.id) is True
        assert ReplyDispatcher.is_running(other.id) is False
    finally:
        with ReplyDispatcher._lock:
            ReplyDispatcher._adopted.pop(target.id, None)
        store.delete_active_run(target.id)
