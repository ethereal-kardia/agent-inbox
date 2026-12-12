"""N3: 新規セッション作成時の exec_policy が実 argv に反映されることを偽バイナリで固定する。

B47 で返信 dispatch は policy を解決していたが、`POST /api/v1/threads` の初回
プロンプト（create_session）は `--yolo` / `--auto` / `--dangerously-skip-permissions`
固定のままだった。readonly/standard で作ったスレッドの「最初の1回」だけ全権限で
走る穴を塞ぐ回帰テスト。
"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402


def _fake_bin(tmp_path, name: str, argv_out: str) -> str:
    path = tmp_path / f"fake_new_{name}.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' \"$@\" > \"$ARGV_OUT\"\n',
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _wait_argv(argv_file: str, timeout: float = 5.0) -> list[str]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(argv_file) and os.path.getsize(argv_file) > 0:
            return [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
        time.sleep(0.02)
    raise AssertionError(f"argv was not recorded: {argv_file}")


def _set_bins(tmp_path, monkeypatch, argv_file):
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes", argv_file))
    monkeypatch.setenv("AGY_BIN", _fake_bin(tmp_path, "agy", argv_file))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", argv_file))


@pytest.mark.parametrize(
    "agent,policy,present,absent,effective",
    [
        ("hermes", "yolo", ["--yolo"], ["-t"], "yolo"),
        ("hermes", "standard", ["--query-file"], ["--yolo", "-t"], "standard"),
        ("hermes", "readonly", ["-t"], ["--yolo"], "readonly"),
        ("agy", "yolo", ["--dangerously-skip-permissions"], ["--mode"], "yolo"),
        ("agy", "standard", ["--mode", "plan"], ["--dangerously-skip-permissions"], "readonly"),
        ("agy", "readonly", ["--mode", "plan"], ["--dangerously-skip-permissions"], "readonly"),
        ("opencode", "yolo", ["--auto"], ["--agent"], "yolo"),
        ("opencode", "standard", ["--agent", "plan"], ["--auto"], "readonly"),
        ("opencode", "readonly", ["--agent", "plan"], ["--auto"], "readonly"),
    ],
)
def test_create_session_argv_follows_policy(tmp_path, monkeypatch, agent, policy, present, absent, effective):
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)

    pid = ReplyDispatcher.create_session(agent, "hello", exec_policy=policy)
    assert pid > 0

    argv = _wait_argv(argv_file)
    for token in present:
        assert token in argv, (agent, policy, argv)
    for token in absent:
        assert token not in argv, (agent, policy, argv)

    # policy はログにも残る（降格が起きたことを後から追える）
    log_dir = str(tmp_path / "logs")
    logs = os.listdir(log_dir)
    assert len(logs) == 1
    log_text = open(os.path.join(log_dir, logs[0]), encoding="utf-8").read()
    assert f"policy={effective}" in log_text


def test_create_session_default_is_still_yolo(tmp_path, monkeypatch):
    """未指定は現行動作（yolo）のまま。"""
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)

    pid = ReplyDispatcher.create_session("hermes", "hello")
    assert pid > 0
    assert "--yolo" in _wait_argv(argv_file)


def test_create_thread_api_applies_readonly_policy(client, tmp_path, monkeypatch):
    """POST /api/v1/threads の exec_policy が初回プロンプトの argv に効く。"""
    headers = _get_auth_headers(client)
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)

    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "hello", "exec_policy": "readonly"},
    )
    assert r.status_code == 202, r.text

    argv = _wait_argv(argv_file)
    assert "-t" in argv
    assert "--yolo" not in argv
