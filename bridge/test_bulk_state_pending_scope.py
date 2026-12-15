"""継続モード(N3): bulk-state の pending exec_policy 束縛がリクエスト内のIDだけを見ていた。

背景:
- `POST /api/v1/threads` で `exec_policy=readonly` を指定すると、スレッドIDが未確定なので
  `pending_exec_policies` に積まれ、新規スレッドが最初に観測された経路で
  `_bind_pending_exec_policies()` が一度だけ thread_states へ書き込む。
- `POST /api/v1/threads/bulk-state`（B85）は、その書き込み前に pending を解決するよう
  なったが、候補としてリクエストに含まれるIDだけを渡していた。一覧取得の正準経路
  （`_load_raw_threads`）は「そのエージェントの全スレッド」から最新の新規スレッドを選ぶ。
  そのため bulk-state では、正しくは作成されたスレッド Y（より新しい・要求に含まれない）
  ではなく、要求に含まれる古い/無関係な新規スレッド X に readonly が吸われる。
- さらに bulk-state は `ReplyDispatcher.bind_created_runs()` を呼んでいなかったため、
  作成 run とスレッドの対応付けが未確定のままヒューリスティックに落ちていた。

実測（修正前）: 隔離 store で bulk-state が X を readonly にし、Y は yolo のまま
（pending も消費済み）。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401
from test_bulk_state_policy_bind import (  # noqa: E402
    _create_readonly_thread,
    _insert_hermes_session,
    _install_fake_hermes,
    _state_rows,
)
from test_pending_policy_restart_leak import _insert_hermes_user_message  # noqa: E402


def test_bulk_state_does_not_steal_pending_from_newer_created_thread(client, tmp_path, monkeypatch):
    """無関係な新規スレッド X への bulk-state が、後から現れた作成スレッド Y のポリシーを奪わない。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)  # セッションを作らず即終了
    _create_readonly_thread(client, headers)

    now = time.time()
    # アプリの一括操作が対象にする無関係な新規スレッド X（やや古い）
    _insert_hermes_session("x", "/home/testuser", now)
    # 実際に作成されたスレッド Y（作成プロンプトと一致・より新しい）。bulk 要求には含まれない
    _insert_hermes_session("y", "/home/testuser", now + 1)
    _insert_hermes_user_message("y", "read only task", now + 1)

    r = client.post(
        "/api/v1/threads/bulk-state",
        headers=headers,
        json={"thread_ids": ["hermes:x"], "patch": {"unread": False}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_ids"] == ["hermes:x"]

    # 一覧取得の正準経路と同じ結果: 最新の新規スレッド Y に readonly が付き、X は yolo のまま
    rows = _state_rows()
    assert rows.get("hermes:y") == "readonly"
    assert rows.get("hermes:x") in (None, "yolo")

    assert client.get("/api/v1/threads/hermes:y", headers=headers).json()["exec_policy"] == "readonly"
    assert client.get("/api/v1/threads/hermes:x", headers=headers).json()["exec_policy"] == "yolo"
