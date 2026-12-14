"""結果取得(export)の回帰テスト。

`/threads/{id}/export` は「結果を受け取る」経路なので、3エージェントすべてで
会話本文が入った markdown を返す必要がある。従来は route が
`startswith("hermes:")` の二択（hermes / それ以外=agy）で分岐していたため、
opencode スレッドの export が本文ゼロの markdown になっていた。
"""

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401
from test_opencode import opencode_env  # noqa: F401  (OPENCODE_DB をシードする fixture)


def test_export_includes_opencode_messages(client, opencode_env):  # noqa: F811
    headers = _get_auth_headers(client)

    # 既存経路（メッセージ取得）では本文が取れていることを先に確認する
    msgs = client.get("/api/v1/threads/opencode:ses_main/messages", headers=headers)
    assert msgs.status_code == 200
    texts = [m["content"] for m in msgs.json()["items"]]
    assert any("Please refactor parser" in t for t in texts)

    res = client.get("/api/v1/threads/opencode:ses_main/export", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["message_count"] == 2, body
    assert "Please refactor parser" in body["markdown"]
    assert "Refactor done" in body["markdown"]
    # 既定では thinking / tool は含めない（既存の hermes 経路と同じ扱い）
    assert "thinking about it" not in body["markdown"]


def test_export_opencode_respects_include_flags(client, opencode_env):  # noqa: F811
    headers = _get_auth_headers(client)
    res = client.get(
        "/api/v1/threads/opencode:ses_main/export?include_thinking=true&include_tools=true",
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["message_count"] == 4, body
    assert "thinking about it" in body["markdown"]
    assert "bash" in body["markdown"]
