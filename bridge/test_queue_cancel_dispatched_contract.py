"""B188: 実行中キュー項目の取り消し応答の契約（Android 側の判断が依存する部分）。

B76 で `DELETE /api/v1/threads/{id}/queue/{item_id}` は、項目が既に dispatch 決定済み
（pump が先頭を原子的に確保し run を spawn した後）だと `removed=false / status="not_found"`
を返す。このとき指示はもう走っている（/threads/{id}/run は running=true）。

Android はこの応答を見ずに「キューから消えた」と扱っていたため、走っている run の
進捗・停止・完了が画面に出ないまま「取り消せた」と表示していた（B188 で修正）。
ここでは bridge 側の契約（removed=false かつ run は実行中）を固定する。
"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _fake_hermes(tmp_path) -> str:
    """1件目 'first' は短く、2件目 'second' は長く寝る偽 hermes。"""
    path = tmp_path / "fake_hermes_cancel.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'msg_file=""\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--query-file" ]; then msg_file="$a"; fi\n'
        '  prev="$a"\n'
        "done\n"
        'msg=$(cat "$msg_file")\n'
        'if [ "$msg" = "first" ]; then sleep 0.3; else sleep 1.5; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _wait(predicate, timeout: float = 10.0, message: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    raise AssertionError(f"timeout waiting for {message}")


def test_delete_of_already_dispatched_item_reports_not_removed_while_running(
    client, tmp_path, monkeypatch
):
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    headers = _get_auth_headers(client)

    # 1本目を走らせる
    r1 = client.post(
        "/api/v1/threads/hermes:h1/reply",
        headers=headers,
        json={"message": "first"},
    )
    assert r1.status_code == 202

    # 2本目をキューへ積む（実行中なので queued）
    r2 = client.post(
        "/api/v1/threads/hermes:h1/queue",
        headers=headers,
        json={"message": "second"},
    )
    assert r2.status_code == 202
    body2 = r2.json()
    assert body2["status"] == "queued"
    item_id = body2["item_id"]

    # 1本目が終わり、reaper が 2本目を dispatch する（pump が先頭を確保）のを待つ
    _wait(
        lambda: ReplyDispatcher.is_running("hermes:h1")
        and all(it["id"] != item_id for it in RunQueue.items("hermes:h1")),
        message="second item dispatched",
    )
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is True

    # 既に dispatch 決定済みの項目への DELETE は removed=false / not_found
    rdel = client.delete(
        f"/api/v1/threads/hermes:h1/queue/{item_id}", headers=headers
    )
    assert rdel.status_code == 200
    body = rdel.json()
    assert body["removed"] is False
    assert body["status"] == "not_found"

    # 指示は実際に走っている（アプリが「消えた」と表示してはいけない状態）
    run_after = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run_after["running"] is True

    _wait(
        lambda: ReplyDispatcher.is_running("hermes:h1") is False,
        message="second run finished",
    )
    finished = client.get(
        "/api/v1/runs", headers=headers, params={"finished_only": "true", "since": 0}
    ).json()
    assert any(run["thread_id"] == "hermes:h1" for run in finished["runs"])
