"""N2: reply / queue の失敗応答（バイナリ不在・不正値）を HTTP で固定する。

アプリは 4xx/5xx をそのままエラー表示に使うので、ここが 500 に化けると
「何が悪いのか分からない」状態になる。従来これらは例外ハンドラ未実行だった
（coverage: main.py の reply/queue の `except FileNotFoundError` 行が missing）。
"""

import sys
import os

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import RunQueue  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def test_reply_with_missing_cli_returns_503(client, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", "/nonexistent/agent-inbox-test/hermes")
    r = client.post(
        "/api/v1/threads/hermes:h1/reply", json={"message": "hello"}, headers=headers
    )
    assert r.status_code == 503, r.text


def test_queue_with_missing_cli_returns_503_and_leaves_no_zombie(client, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", "/nonexistent/agent-inbox-test/hermes")
    r = client.post(
        "/api/v1/threads/hermes:h1/queue", json={"message": "queued"}, headers=headers
    )
    assert r.status_code == 503, r.text
    # 起動できない項目は1回で捨てる（B73）。「積まれたのに走らない」幽霊を残さない。
    assert RunQueue.count("hermes:h1") == 0
    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers)
    assert q.status_code == 200
    assert q.json()["total"] == 0


def test_reply_and_queue_do_not_leave_running_state_on_spawn_failure(client, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", "/nonexistent/agent-inbox-test/hermes")
    client.post("/api/v1/threads/hermes:h1/reply", json={"message": "x"}, headers=headers)
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers)
    assert run.status_code == 200
    assert run.json()["running"] is False
    runs = client.get("/api/v1/runs", headers=headers)
    assert runs.status_code == 200
    assert runs.json()["total"] == 0


def _non_exec_bin(tmp_path, name="hermes_noexec"):
    """実行権限の無いファイル（Popen が PermissionError を返す）。"""
    path = tmp_path / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o644)
    return path


def test_reply_with_non_executable_cli_returns_503(client, tmp_path, monkeypatch):
    """B161: 実行権限の無い CLI は Popen が PermissionError を返す。

    従来は `except FileNotFoundError` にしか当たらず未処理の 500 になっていた
    （実測: TestClient が PermissionError をそのまま送出）。
    """
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", str(_non_exec_bin(tmp_path)))
    r = client.post(
        "/api/v1/threads/hermes:h1/reply", json={"message": "hello"}, headers=headers
    )
    assert r.status_code == 503, r.text
    assert "Permission denied" in r.json()["detail"]
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers)
    assert run.json()["running"] is False


def test_queue_with_non_executable_cli_returns_503_and_drops_item(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", str(_non_exec_bin(tmp_path, "hermes_noexec_q")))
    r = client.post(
        "/api/v1/threads/hermes:h1/queue", json={"message": "queued"}, headers=headers
    )
    assert r.status_code == 503, r.text
    assert "Permission denied" in r.json()["detail"]
    assert RunQueue.count("hermes:h1") == 0
    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers)
    assert q.json()["total"] == 0
    assert q.json()["running"] is False


def test_create_with_non_executable_cli_returns_503(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", str(_non_exec_bin(tmp_path, "hermes_noexec_c")))
    r = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "hello", "exec_policy": "yolo"},
        headers=headers,
    )
    assert r.status_code == 503, r.text
    assert "Permission denied" in r.json()["detail"]
    runs = client.get("/api/v1/runs", headers=headers)
    assert runs.json()["total"] == 0
