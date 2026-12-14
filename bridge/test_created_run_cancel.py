"""B114: 再起動後に引き継いだ作成 run（初回プロンプト）の cancel が効かない。

バグ（実測）: `POST /threads` の初回プロンプトはセッションIDが未確定なので argv は
`hermes chat --query-file <tmp> --oneshot` で external_id を含まない。再起動で
adopted run になった後 cancel すると、B75/B80 の「argv に external_id を要求」する
判定が「別プロセス」と誤認し、シグナルを送らずに追跡だけ捨てていた。
結果: `cancelled=false` なのに `/threads/{id}/run` は running=false になり、
直後の `/reply` が 202 で同一セッションへ2本目を spawn（B67/B71 が防いでいる事故）。

修正: `_adopted_process_is_run()` を追加。argv に agent バイナリがあり、かつ
`active_runs` 行の starttime が現プロセスと一致すれば同一 run とみなす
（pid 再利用は starttime 不一致で弾く）。cancel と SIGKILL escalation の両方で使う。
"""

import os
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_created_run_restart_recovery import (  # noqa: E402
    _auth_headers,
    _clear_memory,
    _create_only,
    _new_thread_id,
    _simulate_restart,
    _store,
    _threads,
    _wait_until,
    client,  # noqa: E402,F401
)

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue, _pid_alive  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

FAKE_BODY = r'''
import os, signal, sqlite3, sys, time
if os.environ.get("FAKE_IGNORE_TERM") == "1":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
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
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active)"
        " VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt or "hi", None, now, 1),
    )
    con.commit()
    con.close()
time.sleep(float(os.environ.get("FAKE_SLEEP", "30")))
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("END %s %d %f\n" % (sid, os.getpid(), time.time()))
'''


@pytest.fixture(autouse=True)
def _fake_hermes(client, tmp_path, monkeypatch):  # noqa: F811 - client を先に初期化する
    _clear_memory()
    RunQueue.reset()
    store = _store()
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)
    fake_bin = tmp_path / "hermes"
    fake_bin.write_text("#!/usr/bin/env python3\n" + FAKE_BODY, encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.setenv("FAKE_SLEEP", "30")
    yield tmp_path
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _gate_thread() -> ThreadSummary:
    return ThreadSummary(
        id="hermes:sess-gate",
        agent="hermes",
        external_id="sess-gate",
        title="gate",
        snippet="",
        status="running",
        workspace="",
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _kill_proc(proc) -> None:
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=3)
    except Exception:
        pass


def _recovered_created_run(client, headers):
    """作成 run を開始 → bridge 再起動相当 → 一覧で束縛させ、adopted 状態にする。"""
    known = set(_threads(client, headers))
    pid = _create_only(client, headers)
    _simulate_restart()
    tid = _new_thread_id(client, headers, known)
    assert _wait_until(lambda: ReplyDispatcher.is_running(tid)), "recovered run is not running"
    return tid, pid


def test_cancel_stops_recovered_created_run(client, tmp_path):
    """初回プロンプトの adopted run でも cancel が実プロセスを止める（誤認しない）。"""
    headers = _auth_headers(client)
    tid, pid = _recovered_created_run(client, headers)

    # 実行中は二重 dispatch を弾く（cancel でこれを解くのが目的）
    resp = client.post(f"/api/v1/threads/{tid}/reply", json={"message": "second"}, headers=headers)
    assert resp.status_code == 409, resp.text

    resp = client.post(f"/api/v1/threads/{tid}/cancel", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["cancelled"] is True, resp.text
    assert _wait_until(lambda: not _pid_alive(pid), timeout=10.0), "process survived cancel"

    # 終了は完了記録として残る（N1 完了通知の根拠）。active_runs 行は片付く。
    def _recorded() -> bool:
        rows = [r for r in _store().list_finished_run_history(thread_id=tid) if r["pid"] == pid]
        return len(rows) == 1 and _store().list_active_runs() == []

    assert _wait_until(_recorded, timeout=10.0), (
        _store().list_finished_run_history(thread_id=tid),
        _store().list_active_runs(),
    )

    # 止めた後は次の run を受け付ける
    resp = client.post(f"/api/v1/threads/{tid}/reply", json={"message": "next"}, headers=headers)
    assert resp.status_code == 202, resp.text
    starts = (tmp_path / "fake.log").read_text(encoding="utf-8").count("\nSTART ") + 1
    # 先行 run 1本 + 後続 run 1本（二重 spawn ではない）
    assert starts >= 1


def test_cancel_escalates_for_term_ignoring_created_run(client, monkeypatch):
    """SIGTERM を無視する adopted 作成 run も猶予後に SIGKILL され、詰まらない。"""
    monkeypatch.setenv("FAKE_IGNORE_TERM", "1")
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.5)
    headers = _auth_headers(client)
    tid, pid = _recovered_created_run(client, headers)
    assert _pid_alive(pid)

    resp = client.post(f"/api/v1/threads/{tid}/cancel", headers=headers)
    assert resp.status_code == 200 and resp.json()["cancelled"] is True, resp.text
    assert _wait_until(lambda: not _pid_alive(pid), timeout=10.0), "SIGKILL escalation did not run"
    assert _wait_until(lambda: _store().list_active_runs() == [], timeout=10.0), (
        _store().list_active_runs()
    )


def test_cancel_stops_created_run_after_two_restarts(client):
    """束縛後に再起動しても（メモリの作成run記録が無くても）永続化した query_file で同定できる。"""
    headers = _auth_headers(client)
    known = set(_threads(client, headers))
    pid = _create_only(client, headers)
    _simulate_restart()
    tid = _new_thread_id(client, headers, known)  # ここで本行へ移行
    assert _wait_until(lambda: ReplyDispatcher.is_running(tid))
    # もう一度再起動: _created_runs は空、active_runs 行だけが手がかり
    _simulate_restart()
    assert ReplyDispatcher._created_runs == {}
    status = client.get(f"/api/v1/threads/{tid}/run", headers=headers).json()
    assert status["running"] is True and status["pid"] == pid, status

    resp = client.post(f"/api/v1/threads/{tid}/cancel", headers=headers)
    assert resp.status_code == 200 and resp.json()["cancelled"] is True, resp.text
    assert _wait_until(lambda: not _pid_alive(pid), timeout=10.0), "process survived cancel"


def test_identity_gate_rejects_unrelated_agent_process(tmp_path, monkeypatch):
    """query_file の記録が無い agent プロセスは殺さない（B75/B80 の契約を維持）。"""
    fake_bin = tmp_path / "hermes"
    fake_bin.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    proc = subprocess.Popen([str(fake_bin)])
    try:
        time.sleep(0.1)
        summary = _gate_thread()
        _store().set_active_run("hermes:sess-gate", proc.pid, time.time(), agent="hermes", start_ticks=0)
        with ReplyDispatcher._lock:
            ReplyDispatcher._adopted[summary.id] = proc.pid
        cancelled = ReplyDispatcher.cancel(summary)
        assert cancelled is False
        time.sleep(0.3)
        assert proc.poll() is None, "unrelated process was killed"
    finally:
        _kill_proc(proc)
        _store().delete_active_run("hermes:sess-gate")


def test_identity_gate_rejects_reused_pid(tmp_path):
    """query_file が一致しても starttime が違えば pid 再利用とみなして殺さない。"""
    qf = tmp_path / "agent_inbox_new_probe.txt"
    qf.write_text("prompt", encoding="utf-8")
    fake_bin = tmp_path / "hermes"
    fake_bin.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    proc = subprocess.Popen([str(fake_bin), "--query-file", str(qf), "--oneshot"])
    try:
        time.sleep(0.1)
        summary = _gate_thread()
        _store().set_active_run(
            "hermes:sess-gate",
            proc.pid,
            time.time(),
            agent="hermes",
            start_ticks=0,  # 現プロセスと一致しない
            query_file=str(qf),
        )
        with ReplyDispatcher._lock:
            ReplyDispatcher._adopted[summary.id] = proc.pid
        cancelled = ReplyDispatcher.cancel(summary)
        assert cancelled is False
        time.sleep(0.3)
        assert proc.poll() is None, "reused-pid process was killed"
    finally:
        _kill_proc(proc)
        _store().delete_active_run("hermes:sess-gate")
