"""B56: 未テストだったルートを実HTTP（TestClient）で固定する回帰テスト。

対象: /threads/{id}, /threads/{id}/state, /messages, /export, /rewind,
/cancel, /devices/{id}, /labels/{label}, /uploads/{filename},
/app/version, /app/apk

方針:
- 画面（Android）が実際に叩く形（ヘッダ・クエリ・パス）で呼ぶ。
- 正常系だけでなく、認証なし401 / 未知ID404 / 入力不正の代表値も固定する。
- 実DBは使わない（test_bridge.client フィクスチャの tmp DB のみ）。
"""

import hashlib
import os
import sqlite3
import subprocess
import tempfile
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

import agent_inbox_bridge.main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402

B56_ROUTES = {
    "/api/v1/threads/{thread_id}": {"get"},
    "/api/v1/threads/{thread_id}/state": {"patch"},
    "/api/v1/threads/{thread_id}/messages": {"get"},
    "/api/v1/threads/{thread_id}/export": {"get"},
    "/api/v1/threads/{thread_id}/rewind": {"post"},
    "/api/v1/threads/{thread_id}/cancel": {"post"},
    "/api/v1/devices/{device_id}": {"delete"},
    "/api/v1/labels/{label}": {"delete"},
    "/api/v1/uploads/{filename}": {"get"},
    "/api/v1/app/version": {"get"},
    "/api/v1/app/apk": {"get"},
}


@pytest.fixture(autouse=True)
def _clean_dispatch():
    """テスト間で run/キューを持ち越さない。"""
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


def _wait(predicate, timeout: float = 10.0, message: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for {message}")


def test_b56_route_inventory_is_registered():
    """11本のルートが消えたら気づけるように openapi で存在を固定する。"""
    paths = bridge_main.app.openapi()["paths"]
    missing = []
    for route, methods in B56_ROUTES.items():
        if route not in paths:
            missing.append(f"{route} (absent)")
            continue
        for method in methods:
            if method not in paths[route]:
                missing.append(f"{method.upper()} {route}")
    assert missing == [], f"routes disappeared: {missing}"


def test_get_thread_detail(client):
    headers = _get_auth_headers(client)

    res = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["id"] == "hermes:h1"
    assert body["agent"] == "hermes"
    assert body["title"] == "Hermes Task"
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["content"] == "Check server"

    assert client.get("/api/v1/threads/hermes:h1").status_code == 401
    assert client.get("/api/v1/threads/hermes:nope", headers=headers).status_code == 404


def test_patch_thread_state(client):
    headers = _get_auth_headers(client)

    res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"starred": True, "exec_policy": "standard", "labels": ["bug"]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["starred"] is True
    assert body["exec_policy"] == "standard"
    assert body["labels"] == ["bug"]

    # 一覧/詳細にも同じ状態が反映される（永続化の確認）
    detail = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    assert detail["starred"] is True
    assert detail["exec_policy"] == "standard"

    bad = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"exec_policy": "root"},
    )
    assert bad.status_code == 422

    assert (
        client.patch("/api/v1/threads/hermes:nope/state", headers=headers, json={"starred": True}).status_code
        == 404
    )
    assert client.patch("/api/v1/threads/hermes:h1/state", json={"starred": True}).status_code == 401


def test_thread_messages_route(client):
    headers = _get_auth_headers(client)

    res = client.get("/api/v1/threads/hermes:h1/messages", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["thread_id"] == "hermes:h1"
    assert body["total"] == 2
    assert body["limit"] == 50 and body["offset"] == 0
    assert body["has_more"] is False
    assert [m["role"] for m in body["items"]] == ["user", "assistant"]

    page = client.get(
        "/api/v1/threads/hermes:h1/messages?limit=1&offset=0&order=desc", headers=headers
    ).json()
    assert page["total"] == 2
    assert page["has_more"] is True
    assert page["items"][0]["role"] == "assistant"

    only_user = client.get("/api/v1/threads/hermes:h1/messages?role=user", headers=headers).json()
    assert only_user["total"] == 1
    assert only_user["items"][0]["content"] == "Check server"

    searched = client.get("/api/v1/threads/hermes:h1/messages?q=ok", headers=headers).json()
    assert searched["total"] == 1
    assert searched["items"][0]["role"] == "assistant"

    assert client.get("/api/v1/threads/hermes:h1/messages").status_code == 401
    assert client.get("/api/v1/threads/hermes:nope/messages", headers=headers).status_code == 404


def test_export_thread_markdown_route(client):
    headers = _get_auth_headers(client)

    res = client.get("/api/v1/threads/hermes:h1/export", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["thread_id"] == "hermes:h1"
    assert body["message_count"] == 2
    assert body["filename"].endswith(".md") and ":" not in body["filename"]
    assert body["markdown"].startswith("# Hermes Task")
    assert "## User" in body["markdown"] and "## Assistant" in body["markdown"]
    assert "Check server" in body["markdown"]

    assert client.get("/api/v1/threads/hermes:h1/export").status_code == 401
    assert client.get("/api/v1/threads/hermes:nope/export", headers=headers).status_code == 404


def test_rewind_thread_route(client):
    headers = _get_auth_headers(client)

    # 実 Hermes の sessions は rewind_count を持つ（フィクスチャは縮小スキーマ）
    db_path = os.environ["HERMES_STATE_DB"]
    with sqlite3.connect(db_path) as conn:
        conn.execute("ALTER TABLE sessions ADD COLUMN rewind_count INTEGER")
        conn.commit()

    # inclusive=True → 指定メッセージ以降（id>=2）を無効化して1件消える
    res = client.post(
        "/api/v1/threads/hermes:h1/rewind",
        headers=headers,
        json={"message_id": "2", "inclusive": True},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body == {"thread_id": "hermes:h1", "message_id": "2", "removed_count": 1}

    after = client.get("/api/v1/threads/hermes:h1/messages", headers=headers).json()
    assert after["total"] == 1
    assert after["items"][0]["id"] == "1"

    with sqlite3.connect(db_path) as conn:
        active = [r[0] for r in conn.execute("SELECT id FROM messages WHERE session_id='h1' AND active=1")]
        count, rewind_count = conn.execute(
            "SELECT message_count, rewind_count FROM sessions WHERE id='h1'"
        ).fetchone()
    assert active == [1]
    assert count == 1
    assert rewind_count == 1

    # 以降に有効メッセージが無いので inclusive=False は 0 件
    again = client.post(
        "/api/v1/threads/hermes:h1/rewind",
        headers=headers,
        json={"message_id": "1", "inclusive": False},
    )
    assert again.status_code == 200
    assert again.json()["removed_count"] == 0

    # エラー系: 非数値400 / 存在しないID404 / agy は未対応400 / 未知スレッド404 / 認証なし401
    assert (
        client.post(
            "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "abc"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/threads/hermes:h1/rewind", headers=headers, json={"message_id": "9999"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/threads/agy:a1/rewind", headers=headers, json={"message_id": "1"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/threads/hermes:nope/rewind", headers=headers, json={"message_id": "1"}
        ).status_code
        == 404
    )
    assert client.post("/api/v1/threads/hermes:h1/rewind", json={"message_id": "1"}).status_code == 401


def test_cancel_thread_route(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)

    # 未実行なら not_running（200、404 にしない）
    idle = client.post("/api/v1/threads/hermes:h1/cancel", headers=headers)
    assert idle.status_code == 200
    assert idle.json() == {"thread_id": "hermes:h1", "cancelled": False, "status": "not_running"}

    fake_bin = tmp_path / "fake_hermes_cancel.sh"
    fake_bin.write_text("#!/usr/bin/env bash\necho started\nsleep 8\necho finished\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    started = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "long"})
    assert started.status_code == 202
    _wait(lambda: ReplyDispatcher.is_running("hermes:h1"), message="run started")

    killed = client.post("/api/v1/threads/hermes:h1/cancel", headers=headers)
    assert killed.status_code == 200, killed.text
    assert killed.json()["cancelled"] is True
    assert killed.json()["status"] == "cancelled"

    # 実行中 run が実際に止まり、追跡からも消える
    _wait(lambda: not ReplyDispatcher.is_running("hermes:h1"), message="run stopped")
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is False

    second = client.post("/api/v1/threads/hermes:h1/cancel", headers=headers)
    assert second.status_code == 200
    assert second.json()["cancelled"] is False

    assert client.post("/api/v1/threads/hermes:nope/cancel", headers=headers).status_code == 404
    assert client.post("/api/v1/threads/hermes:h1/cancel").status_code == 401


def test_cancel_thread_route_kills_adopted_run(client):
    """bridge 再起動で引き継いだ run（_active_procs に無い）も /cancel で止まる。

    B80 以降 adopted 分岐は cmdline が「external_id を持つ agent 実行」に見える時だけ
    シグナルを送るので、偽 CLI は argv に `hermes` と session id を持つ形にする
    （in-memory の proc は持たないため、効くのは adopted ブランチ）。
    """
    headers = _get_auth_headers(client)
    fake_dir = tempfile.mkdtemp(prefix="b56-fake-hermes-")
    fake = os.path.join(fake_dir, "hermes")
    with open(fake, "w") as f:
        f.write("#!/bin/sh\nwhile :; do sleep 0.3; done\n")
    os.chmod(fake, 0o755)
    proc = subprocess.Popen([fake, "chat", "--resume", "h1"], start_new_session=True)
    ReplyDispatcher._adopted["hermes:h1"] = proc.pid
    try:
        assert ReplyDispatcher.is_running("hermes:h1") is True

        res = client.post("/api/v1/threads/hermes:h1/cancel", headers=headers)
        assert res.status_code == 200, res.text
        assert res.json()["cancelled"] is True

        proc.wait(timeout=5)
        assert ReplyDispatcher.is_running("hermes:h1") is False
        assert "hermes:h1" not in ReplyDispatcher._adopted
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        ReplyDispatcher._adopted.pop("hermes:h1", None)


def test_delete_device_by_id_route(client):
    p1 = client.post("/api/v1/pair/create").json()
    t1 = client.post(
        "/api/v1/pair/exchange", json={"pair_token": p1["pair_token"], "device_name": "Phone"}
    ).json()["access_token"]
    h1 = {"Authorization": f"Bearer {t1}"}
    p2 = client.post("/api/v1/pair/create").json()
    client.post("/api/v1/pair/exchange", json={"pair_token": p2["pair_token"], "device_name": "Tablet"})

    devices = client.get("/api/v1/devices", headers=h1).json()["items"]
    tablet = next(d for d in devices if d["device_name"] == "Tablet")

    res = client.delete(f"/api/v1/devices/{tablet['device_id']}", headers=h1)
    assert res.status_code == 200, res.text
    assert res.json()["device_id"] == tablet["device_id"]
    assert res.json()["revoked"] is True
    assert res.json()["revoked_at"]

    # 既に失効済みでも同じ revoked_at を返す（冪等）
    again = client.delete(f"/api/v1/devices/{tablet['device_id']}", headers=h1)
    assert again.status_code == 200
    assert again.json()["revoked_at"] == res.json()["revoked_at"]

    assert client.delete("/api/v1/devices/unknown-device", headers=h1).status_code == 404
    assert client.delete(f"/api/v1/devices/{tablet['device_id']}").status_code == 401


def test_delete_label_by_path_route(client):
    headers = _get_auth_headers(client)
    for thread_id, labels in (("hermes:h1", ["bug", "ui"]), ("agy:a1", ["bug"])):
        assert (
            client.patch(
                f"/api/v1/threads/{thread_id}/state", headers=headers, json={"labels": labels}
            ).status_code
            == 200
        )

    listed = client.get("/api/v1/labels", headers=headers).json()["labels"]
    counts = {lbl["name"]: lbl["count"] for lbl in listed}
    assert counts == {"bug": 2, "ui": 1}

    res = client.delete("/api/v1/labels/bug", headers=headers)
    assert res.status_code == 200, res.text
    assert res.json() == {"name": "bug", "updated_count": 2}

    remaining = client.get("/api/v1/labels", headers=headers).json()["labels"]
    assert [lbl["name"] for lbl in remaining] == ["ui"]

    zero = client.delete("/api/v1/labels/ghost", headers=headers)
    assert zero.status_code == 200
    assert zero.json()["updated_count"] == 0

    assert client.delete("/api/v1/labels/%20%20", headers=headers).status_code == 422
    assert client.delete("/api/v1/labels/bug").status_code == 401


def test_get_upload_by_filename_route(client, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(tmp_path))
    headers = _get_auth_headers(client)

    payload = b"\x89PNG\r\n\x1a\nb56-bytes"
    up_headers = dict(headers, **{"X-Filename": "shot.png", "Content-Type": "image/png"})
    up = client.post("/api/v1/uploads", content=payload, headers=up_headers)
    assert up.status_code == 200
    # 保存名は <timestamp>_<random>_<元名>。アプリは path の basename で取得する
    stored_name = os.path.basename(up.json()["path"])
    assert stored_name.endswith("_shot.png")

    res = client.get(f"/api/v1/uploads/{stored_name}", headers=headers)
    assert res.status_code == 200
    assert res.content == payload
    assert stored_name in res.headers.get("content-disposition", "")

    assert client.get("/api/v1/uploads/missing.png", headers=headers).status_code == 404
    # パストラバーサル片（".." を含む名前）はパス正規化を経ずにファイル名として拒否される
    assert client.get("/api/v1/uploads/a..b.txt", headers=headers).status_code == 400
    assert client.get("/api/v1/uploads/..%5Csecret.txt", headers=headers).status_code == 400
    assert client.get(f"/api/v1/uploads/{stored_name}").status_code == 401


def test_app_version_and_apk_routes(client, tmp_path, monkeypatch):
    apk_dir = tmp_path / "apk"
    apk_dir.mkdir()
    monkeypatch.setattr(bridge_main, "APK_DEBUG_DIR", apk_dir)

    # 未ビルドは 404（アプリ側の更新チェックはここを握る）
    assert client.get("/api/v1/app/version").status_code == 404
    assert client.get("/api/v1/app/apk").status_code == 404

    apk_bytes = b"PK\x03\x04b56-fake-apk-payload"
    (apk_dir / "app-debug.apk").write_bytes(apk_bytes)

    version = client.get("/api/v1/app/version")
    assert version.status_code == 200
    body = version.json()
    assert body["version_code"] == 1
    assert body["apk_url"] == "/api/v1/app/apk"
    assert body["size_bytes"] == len(apk_bytes)
    assert body["sha256"] == hashlib.sha256(apk_bytes).hexdigest()

    apk = client.get("/api/v1/app/apk")
    assert apk.status_code == 200
    assert apk.content == apk_bytes
    assert apk.headers["content-type"] == "application/vnd.android.package-archive"
    assert "agent-inbox.apk" in apk.headers.get("content-disposition", "")

    # latest.json があれば版番号とURLを上書きし、apk_url 未指定は既定値で補完する
    (apk_dir / "latest.json").write_text('{"version_code": 42, "version_name": "0.1.42"}', encoding="utf-8")
    meta = client.get("/api/v1/app/version").json()
    assert meta["version_code"] == 42
    assert meta["version_name"] == "0.1.42"
    assert meta["apk_url"] == "/api/v1/app/apk"

    # 壊れた latest.json は無視して実ファイルから算出する
    (apk_dir / "latest.json").write_text("{not json", encoding="utf-8")
    fallback = client.get("/api/v1/app/version").json()
    assert fallback["sha256"] == hashlib.sha256(apk_bytes).hexdigest()
    assert fallback["size_bytes"] == len(apk_bytes)
