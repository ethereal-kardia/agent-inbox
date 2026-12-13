"""B96: 失敗した作成 run が後続の作成 run の追跡を潰す（継続モードで発見・N1/N3）。

`POST /api/v1/threads` の初回プロンプトは、作成直前のスレッド一覧との差分で
1:1 対応付けする（B90）。しかし CLI が認証エラー等で「セッションを作らずに」終了した
run は `_created_runs` に未対応付けのまま残り、対応付けの母数に入り続ける。
その状態で次の作成が成功すると「未対応付け rec 2 / 新規スレッド 1」で数が合わず、
`bind_created_runs()` は何もしない（曖昧なら束縛しない安全側）。結果、成功した run は
追跡されず、`/runs` に載らない・cancel 不可・完了通知(N1)が落ちる・実行中の /reply が
二重 spawn になる。TTL（900秒）まで続く。

修正の契約:
  - セッションを作らずに終了し猶予を過ぎた rec は母数から外し、`_created_runs` から捨てる
  - 対応付けの数合わせで「終了済みで、自分の稼働窓に新規スレッドが1本も現れていない rec」は
    母数から外す（失敗 rec の即時混入を猶予を待たずに解消する）
  - 猶予内でも、生きている rec だけで数が合うなら束縛を進める
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401
from test_created_run_tracking import (  # noqa: E402
    _clear_memory,
    _store,
    _wait_finished,
    _wait_thread,
)

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402

FAKE_SOURCE = r'''
import os, sqlite3, sys, time
args = sys.argv[1:]
sid = os.environ.get("FAKE_SESSION_ID")
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
if not sid:
    sid = "sess-" + (prompt.strip()[:20].replace(" ", "_") or "anon")
log = os.environ["FAKE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write("START %s %f\n" % (sid, time.time()))
if "--resume" not in args and not os.environ.get("FAKE_NO_SESSION"):
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, None, None, os.environ.get("FAKE_CWD") or "/home/testuser",
         now, now, None, 1, None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt or "hi", None, now, 1),
    )
    con.commit()
    con.close()
time.sleep(float(os.environ.get("FAKE_SLEEP", "2")))
with open(log, "a", encoding="utf-8") as fh:
    fh.write("END %s %f\n" % (sid, time.time()))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


@pytest.fixture(autouse=True)
def _fake_hermes(client, tmp_path):  # noqa: F811 - client を先に初期化するため依存させる
    _clear_memory()
    RunQueue.reset()
    ReplyDispatcher.attach_store(_store())
    RunQueue.attach(_store())
    fake_py = tmp_path / "fake_hermes.py"
    fake_py.write_text(FAKE_SOURCE, encoding="utf-8")
    fake_sh = tmp_path / "fake_hermes.sh"
    fake_sh.write_text(f"#!/usr/bin/env bash\nexec python3 {fake_py} \"$@\"\n", encoding="utf-8")
    fake_sh.chmod(0o755)
    os.environ["HERMES_BIN"] = str(fake_sh)
    os.environ["AGENT_INBOX_REPLY_LOG_DIR"] = str(tmp_path / "logs")
    os.environ["FAKE_LOG"] = str(tmp_path / "fake.log")
    os.environ["FAKE_SLEEP"] = "2"
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)
    yield tmp_path
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)


def _post_create(client, headers, prompt):
    r = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": prompt},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    return r.json()["pid"]


def test_failed_create_does_not_block_the_next_create(client, _fake_hermes):
    """セッションを作らずに終了した作成 run が、後続の成功した作成 run の追跡を潰す。"""
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SLEEP"] = "0.3"
    headers = _get_auth_headers(client)
    failed_pid = _post_create(client, headers, "failme")
    time.sleep(3.0)  # 失敗 run は終了済み・セッション無し（猶予30s内）

    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ["FAKE_SESSION_ID"] = "retry-1"
    os.environ["FAKE_SLEEP"] = "30"
    ok_pid = _post_create(client, headers, "retry")
    thread_id = _wait_thread(client, headers, "hermes:retry-1")

    status = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
    assert status["running"] is True, "successful created run must be tracked"
    assert status["pid"] == ok_pid
    runs = client.get("/api/v1/runs", headers=headers).json()["runs"]
    assert [r for r in runs if r["thread_id"] == thread_id], "created run must show in /runs"

    # 追跡されていないと 202 になり、同じセッションへ二重 spawn する（N3/B90 の穴）
    rep = client.post(
        f"/api/v1/threads/{thread_id}/reply", json={"message": "dup"}, headers=headers
    )
    assert rep.status_code == 409, "reply during a tracked created run must not double-spawn"

    # 片付け: 長生き run を止める（テスト間の環境変数漏れ防止）
    os.environ["FAKE_SLEEP"] = "0.1"
    client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    assert ReplyDispatcher.created_run_tracked(failed_pid) in (True, False)


def test_failed_create_is_forgotten_after_grace(client, _fake_hermes):
    """猶予を過ぎてセッションを作らなかった作成 run は母数から外れ、高速経路も戻る。"""
    os.environ["AGENT_INBOX_CREATED_UNBOUND_GRACE"] = "0.5"
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SLEEP"] = "0.2"
    headers = _get_auth_headers(client)
    pid = _post_create(client, headers, "failme")
    time.sleep(1.5)

    assert ReplyDispatcher.created_run_finished_without_thread(pid) is True
    # 一覧を1回踏むと対応付けパスが走る（従来は TTL 900s まで rec が残り、単票は全列挙へ落ち続けた）
    client.get("/api/v1/threads", headers=headers)
    assert ReplyDispatcher.created_run_tracked(pid) is False, "failed create must be dropped"
    assert ReplyDispatcher.has_unbound_created_runs() is False, "fast path must recover"


def test_alive_create_still_binds_after_a_failed_one(client, _fake_hermes):
    """失敗 rec が残っていても、生きている rec だけで数が合えば束縛する。"""
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SLEEP"] = "0.3"
    headers = _get_auth_headers(client)
    _post_create(client, headers, "failme")
    time.sleep(3.0)

    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ["FAKE_SESSION_ID"] = "alive-1"
    os.environ["FAKE_SLEEP"] = "10"
    pid = _post_create(client, headers, "alive")
    thread_id = _wait_thread(client, headers, "hermes:alive-1")
    status = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
    assert status["running"] is True and status["pid"] == pid

    # 完了通知(N1)まで届くこと（cancel で終了させて差分APIに出る）
    client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    hits = _wait_finished(client, headers, thread_id, 1)
    assert hits[0]["running"] is False
