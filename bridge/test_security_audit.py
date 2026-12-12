"""B60: セキュリティ監査（認証棚卸し・ペアリングトークン・/ pair のIP制限・コマンドインジェクション）。

方針:
- ルートの認証要否は「依存グラフ」で機械的に検査する（人手のリスト漏れを防ぐ）。
  例外は明示的な公開許可リスト（health / app 配布 / ペアリング）だけ。
- ペアリングは TTL(300s)・単回使用・失効・改ざんを実HTTPで固定する。
- dispatch は一時ファイル + argv 配列なのでシェル解釈されない。偽バイナリで本文が
  1バイトも変わらず渡り、`$(...)` 等が実行されないことを固定する。
- 実DBは使わない（tmp_path 隔離）。
"""

import os
import sqlite3
import stat
import time

import jwt
import pytest
from fastapi.routing import APIRoute

from test_bridge import _get_auth_headers, client  # noqa: F401

import agent_inbox_bridge.main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.main import app, authenticate_user  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

# 認証不要で 200 を返してよいルート（意図的な公開）。
# 追加する時は「なぜ公開か」をこのコメントに書く。
PUBLIC_ROUTES = {
    ("/api/v1/health", "GET"),  # 死活監視。秘密情報を返さない
    ("/api/v1/app/version", "GET"),  # 未認証でAPK更新を確認する（配布用）
    ("/api/v1/app/apk", "GET"),  # 未認証でAPKをDLする（配布用）
    ("/api/v1/pair/create", "POST"),  # ペアリングトークン発行（IP制限あり）
    ("/api/v1/pair/exchange", "POST"),  # トークン→JWT交換（トークン保持が前提）
    ("/api/v1/pair/tailscale", "POST"),  # Tailscale whois で所有者を検証
    ("/pair", "GET"),  # ペアリング用QRページ（IP制限あり）
}


def _api_routes():
    out = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if not route.path.startswith("/api/") and route.path != "/pair":
            continue
        for method in sorted(route.methods):
            if method in ("HEAD", "OPTIONS"):
                continue
            out.append((route, method))
    return out


def _depends_on_auth(dependant) -> bool:
    for dep in dependant.dependencies:
        if dep.call is authenticate_user:
            return True
        if _depends_on_auth(dep):
            return True
    return False


def test_every_api_route_declares_auth_or_is_publicly_allowlisted():
    """未認証で叩けるルートを明示リスト以外に作らせない（棚卸しの自動化）。"""
    leaks = []
    for route, method in _api_routes():
        key = (route.path, method)
        if key in PUBLIC_ROUTES:
            continue
        if _depends_on_auth(route.dependant):
            continue
        leaks.append(f"{method} {route.path}")
    assert leaks == [], f"routes without auth: {leaks}"


def test_auth_detector_actually_sees_dependencies():
    """検出器が常にTrue/Falseを返して素通りしていないことの自己検査。"""
    routes = {route.path: route for route, _ in _api_routes()}
    assert _depends_on_auth(routes["/api/v1/threads"].dependant) is True
    assert _depends_on_auth(routes["/api/v1/health"].dependant) is False
    assert _depends_on_auth(routes["/api/v1/threads/{thread_id}/context"].dependant) is True


def test_public_allowlist_is_still_exactly_the_expected_set():
    """公開リストが増えたら気づけるように、実ルート側との差分も検査する。"""
    public_actual = {
        (route.path, method)
        for route, method in _api_routes()
        if not _depends_on_auth(route.dependant)
    }
    unexpected = public_actual - PUBLIC_ROUTES
    assert unexpected == set(), f"new unauthenticated routes: {unexpected}"


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/threads"),
        ("GET", "/api/v1/threads/stale"),
        ("GET", "/api/v1/threads/hermes:h1"),
        ("GET", "/api/v1/threads/hermes:h1/messages"),
        ("GET", "/api/v1/threads/hermes:h1/context"),
        ("GET", "/api/v1/threads/hermes:h1/export"),
        ("PATCH", "/api/v1/threads/hermes:h1/state"),
        ("POST", "/api/v1/threads/hermes:h1/reply"),
        ("POST", "/api/v1/threads/hermes:h1/cancel"),
        ("GET", "/api/v1/threads/hermes:h1/queue"),
        ("GET", "/api/v1/threads/hermes:h1/run"),
        ("POST", "/api/v1/threads/hermes:h1/rewind"),
        ("GET", "/api/v1/runs"),
        ("GET", "/api/v1/models"),
        ("GET", "/api/v1/workspaces"),
        ("GET", "/api/v1/workspaces/browse"),
        ("POST", "/api/v1/threads"),
        ("POST", "/api/v1/uploads"),
        ("GET", "/api/v1/uploads"),
        ("GET", "/api/v1/uploads/x.txt"),
        ("DELETE", "/api/v1/uploads/x.txt"),
        ("GET", "/api/v1/preferences"),
        ("PUT", "/api/v1/preferences"),
        ("POST", "/api/v1/threads/bulk-state"),
        ("POST", "/api/v1/search/rebuild"),
        ("GET", "/api/v1/labels"),
        ("GET", "/api/v1/stats"),
        ("GET", "/api/v1/backup/export"),
        ("POST", "/api/v1/backup/import"),
        ("GET", "/api/v1/devices"),
        ("DELETE", "/api/v1/devices/dev-1"),
    ],
)
def test_protected_routes_reject_unauthenticated(client, method, path):
    r = client.request(method, path, json={})
    assert r.status_code == 401, f"{method} {path} -> {r.status_code}"


def test_pair_create_is_ip_restricted():
    """/pair ページと同じIP制限。LAN の未認証ホストが自己ペアリングできない。"""
    from fastapi.testclient import TestClient

    lan = TestClient(app, client=("10.0.0.20", 50000))
    r = lan.post("/api/v1/pair/create")
    assert r.status_code == 403

    external = TestClient(app, client=("203.0.113.9", 50000))
    assert external.post("/api/v1/pair/create").status_code == 403

    ts = TestClient(app, client=("100.64.0.10", 50000))
    assert ts.post("/api/v1/pair/create").status_code == 200


def test_pair_token_ttl_is_300_seconds(client):
    from datetime import datetime, timezone

    r = client.post("/api/v1/pair/create")
    assert r.status_code == 200
    expires = datetime.fromisoformat(r.json()["expires_at"])
    delta = (expires - datetime.now(timezone.utc)).total_seconds()
    assert 290 <= delta <= 305, delta
    # トークンは 256bit（token_urlsafe(32) = 43 文字）
    assert len(r.json()["pair_token"]) >= 43


def test_pair_token_single_use(client):
    token = client.post("/api/v1/pair/create").json()["pair_token"]
    first = client.post("/api/v1/pair/exchange", json={"pair_token": token})
    assert first.status_code == 200
    second = client.post("/api/v1/pair/exchange", json={"pair_token": token})
    assert second.status_code == 401


def test_expired_pair_token_is_rejected(client):
    token = client.post("/api/v1/pair/create").json()["pair_token"]
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE pair_tokens SET expires_at = ? WHERE token = ?", (time.time() - 1, token))
    r = client.post("/api/v1/pair/exchange", json={"pair_token": token})
    assert r.status_code == 401


def test_unknown_and_malformed_pair_token_rejected(client):
    assert client.post("/api/v1/pair/exchange", json={"pair_token": "nope"}).status_code == 401
    assert client.post("/api/v1/pair/exchange", json={"pair_token": ""}).status_code == 401


def test_tampered_jwt_rejected(client):
    headers = _get_auth_headers(client)
    good = headers["Authorization"].split(" ", 1)[1]
    bad = good[:-2] + ("aa" if not good.endswith("aa") else "bb")
    r = client.get("/api/v1/threads", headers={"Authorization": f"Bearer {bad}"})
    assert r.status_code == 401


def test_expired_jwt_rejected(client):
    headers = _get_auth_headers(client)
    good = headers["Authorization"].split(" ", 1)[1]
    payload = jwt.decode(good, options={"verify_signature": False})
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    with sqlite3.connect(db_path) as conn:
        secret = conn.execute("SELECT value FROM config WHERE key='jwt_secret'").fetchone()[0]
    expired = jwt.encode({**payload, "exp": int(time.time()) - 60}, secret, algorithm="HS256")
    r = client.get("/api/v1/threads", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401


def test_revoked_device_jwt_rejected(client):
    headers = _get_auth_headers(client)
    devices = client.get("/api/v1/devices", headers=headers).json()
    device_id = devices["items"][0]["device_id"]
    assert client.delete(f"/api/v1/devices/{device_id}", headers=headers).status_code == 200
    r = client.get("/api/v1/threads", headers=headers)
    assert r.status_code == 401


def test_jwt_without_registered_device_rejected(client):
    """jti が paired_devices に無い（＝削除済み/捏造）トークンは通さない。"""
    headers = _get_auth_headers(client)
    payload = jwt.decode(headers["Authorization"].split(" ", 1)[1], options={"verify_signature": False})
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    with sqlite3.connect(db_path) as conn:
        secret = conn.execute("SELECT value FROM config WHERE key='jwt_secret'").fetchone()[0]
        conn.execute("DELETE FROM paired_devices WHERE device_id = ?", (payload["jti"],))
    r = client.get("/api/v1/threads", headers=headers)
    assert r.status_code == 401


# --- コマンドインジェクション（query-file 経由） ---------------------------------


def _fake_hermes(tmp_path, argv_out: str, body_out: str) -> str:
    path = tmp_path / "fake_hermes.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$@" > "$ARGV_OUT"\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--query-file" ]; then cp "$a" "$BODY_OUT"; fi\n'
        '  prev="$a"\n'
        "done\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def test_dispatch_does_not_shell_interpret_message(tmp_path, monkeypatch):
    argv_out = str(tmp_path / "argv.txt")
    body_out = str(tmp_path / "body.txt")
    pwn = tmp_path / "pwned"
    monkeypatch.setenv("ARGV_OUT", argv_out)
    monkeypatch.setenv("BODY_OUT", body_out)
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path, argv_out, body_out))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    hostile = (
        "$(touch " + str(pwn) + ")\n"
        "`touch " + str(pwn) + ".2`\n"
        "a; touch " + str(pwn) + ".3 && rm -rf /tmp/nope\n"
        "pipe | tee /tmp/x > /dev/null\n"
    )
    thread = ThreadSummary(
        id="hermes:inj",
        agent="hermes",
        external_id="inj",
        title="t",
        snippet="s",
        status="idle",
        workspace=str(tmp_path),
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )
    ReplyDispatcher._active_procs.pop(thread.id, None)
    pid = ReplyDispatcher.dispatch(thread, hostile)
    assert pid > 0

    deadline = time.time() + 5
    while time.time() < deadline and not os.path.exists(body_out):
        time.sleep(0.02)
    assert os.path.exists(body_out), "fake hermes did not receive --query-file"
    assert open(body_out, encoding="utf-8").read() == hostile.strip()
    argv = open(argv_out, encoding="utf-8").read()
    assert "--query-file" in argv
    # シェル解釈されていない = マーカーファイルが作られない
    assert not pwn.exists()
    assert not (tmp_path / "pwned.2").exists()
    assert not (tmp_path / "pwned.3").exists()

    try:
        ReplyDispatcher._active_procs[thread.id].wait(timeout=5)
    except Exception:
        pass


def test_agy_print_argument_is_not_wrapped_in_shell(tmp_path, monkeypatch):
    """agy は --print=<body> で argv 渡し。シェルを介さないので本文はそのまま1引数。"""
    argv_out = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_out)
    fake = tmp_path / "fake_agy.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        '"$@" > /dev/null 2>&1 || true\n'
        'printf \'%s\\n\' "$@" > "$ARGV_OUT"\n',
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("AGY_BIN", str(fake))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    body = "ok $(id) ; rm -rf /"
    thread = ThreadSummary(
        id="agy:inj",
        agent="agy",
        external_id="inj",
        title="t",
        snippet="s",
        status="idle",
        workspace=str(tmp_path),
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher.dispatch(thread, body)

    deadline = time.time() + 5
    lines = []
    while time.time() < deadline:
        if os.path.exists(argv_out):
            lines = [ln for ln in open(argv_out, encoding="utf-8").read().split("\n") if ln]
            if any(ln.startswith("--print=") for ln in lines):
                break
        time.sleep(0.02)
    assert f"--print={body}" in lines
    try:
        ReplyDispatcher._active_procs[thread.id].wait(timeout=5)
    except Exception:
        pass
