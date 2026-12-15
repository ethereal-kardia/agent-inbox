"""B210: opencode の readonly/standard が実質的にシェル実行可能だったのを固定する。

`opencode run --agent plan` は edit を拒否するが bash は拒否しない（実測: 1.19.6 で
`touch /tmp/oc_plan_probe.txt` が実行されファイルが作られた）。opencode に deny 用の
CLI フラグは無いが、`OPENCODE_CONFIG_CONTENT` に permission を書くと
bash/edit を deny できる（実測で同じコマンドが拒否された）。
ここでは dispatch / create_session が非 yolo の時だけその環境を渡すこと、
yolo では渡さないこと、既存の OPENCODE_CONFIG_CONTENT を壊さないことを固定する。
"""

import json
import os
import stat
import sys
import time
from typing import Literal, cast

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    opencode_policy_env,
)
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


def _fake_bin(tmp_path, name: str, env_out: str) -> str:
    """argv と OPENCODE_CONFIG_CONTENT をファイルへ記録する偽バイナリ。"""
    path = tmp_path / f"fake_env_{name}.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$@" > "$ARGV_OUT"\n'
        'printf \'%s\' "${OPENCODE_CONFIG_CONTENT-__UNSET__}" > "$ENV_OUT"\n',
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _wait_file(path: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return open(path, encoding="utf-8").read()
        time.sleep(0.02)
    raise AssertionError(f"not recorded: {path}")


def _thread(policy: str) -> ThreadSummary:
    return ThreadSummary(
        id="opencode:o1",
        agent="opencode",
        external_id="o1",
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-16T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy=cast(Literal["yolo", "standard", "readonly"], policy),
    )


def test_helper_yolo_is_none_and_non_yolo_denies_bash(monkeypatch):
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    assert opencode_policy_env("yolo") is None
    for policy in ("readonly", "standard"):
        env = opencode_policy_env(policy)
        assert env is not None
        cfg = json.loads(cast(dict, env)["OPENCODE_CONFIG_CONTENT"])
        assert cfg["permission"]["bash"] == "deny"
        assert cfg["permission"]["edit"] == "deny"
        # 親プロセスの他の環境変数は保つ
        assert env["PATH"] == os.environ["PATH"]


def test_helper_merges_existing_config_content(monkeypatch):
    monkeypatch.setenv(
        "OPENCODE_CONFIG_CONTENT",
        json.dumps({"provider": {"x": 1}, "permission": {"webfetch": "allow", "bash": "allow"}}),
    )
    env = opencode_policy_env("readonly")
    assert env is not None
    cfg = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert cfg["provider"] == {"x": 1}
    assert cfg["permission"]["webfetch"] == "allow"
    assert cfg["permission"]["bash"] == "deny"
    assert cfg["permission"]["edit"] == "deny"
    # monkeypatch で壊れた値でも ours を書いて進む
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", "{not-json")
    env2 = opencode_policy_env("readonly")
    assert env2 is not None
    cfg = json.loads(env2["OPENCODE_CONFIG_CONTENT"])
    assert cfg["permission"]["bash"] == "deny"


@pytest.mark.parametrize("policy", ["readonly", "standard"])
def test_dispatch_opencode_non_yolo_passes_deny_env(tmp_path, monkeypatch, policy):
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    argv_file = str(tmp_path / "argv.txt")
    env_file = str(tmp_path / "env.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("ENV_OUT", env_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", env_file))

    thread = _thread(policy)
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    assert ReplyDispatcher.dispatch(thread, "hello") > 0

    cfg = json.loads(_wait_file(env_file))
    assert cfg["permission"]["bash"] == "deny"
    assert cfg["permission"]["edit"] == "deny"


def test_dispatch_opencode_yolo_does_not_inject_env(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    argv_file = str(tmp_path / "argv.txt")
    env_file = str(tmp_path / "env.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("ENV_OUT", env_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", env_file))

    thread = _thread("yolo")
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    assert ReplyDispatcher.dispatch(thread, "hello") > 0
    assert _wait_file(env_file) == "__UNSET__"


@pytest.mark.parametrize("policy,denied", [("readonly", True), ("standard", True), ("yolo", False)])
def test_create_session_opencode_policy_env(tmp_path, monkeypatch, policy, denied):
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    argv_file = str(tmp_path / "argv.txt")
    env_file = str(tmp_path / "env.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("ENV_OUT", env_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", env_file))

    assert ReplyDispatcher.create_session("opencode", "hello", exec_policy=policy) > 0
    raw = _wait_file(env_file)
    if denied:
        cfg = json.loads(raw)
        assert cfg["permission"]["bash"] == "deny"
        assert cfg["permission"]["edit"] == "deny"
    else:
        assert raw == "__UNSET__"


def test_reply_api_opencode_readonly_passes_deny_env(client, tmp_path, monkeypatch):
    """HTTP 経由（状態ストアの exec_policy=readonly）でも同じ環境が渡る。"""
    import sqlite3

    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    headers = _get_auth_headers(client)
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO thread_states (thread_id, updated_at, exec_policy) "
        "VALUES ('opencode:o1', ?, 'readonly')",
        (time.time(),),
    )
    conn.commit()
    conn.close()

    argv_file = str(tmp_path / "argv.txt")
    env_file = str(tmp_path / "env.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("ENV_OUT", env_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", env_file))

    # opencode:o1 が実在するようアダプタを差し替える
    import agent_inbox_bridge.main as main_mod
    from agent_inbox_bridge.adapters import OpenCodeAdapter

    monkeypatch.setattr(OpenCodeAdapter, "get_thread", classmethod(lambda cls, sid: _thread("readonly") if sid == "o1" else None))
    monkeypatch.setattr(
        OpenCodeAdapter,
        "get_threads",
        classmethod(lambda cls, *a, **k: [_thread("readonly")]),
    )
    monkeypatch.setattr(main_mod, "_pending_bindings_exist", lambda: False)

    r = client.post("/api/v1/threads/opencode:o1/reply", headers=headers, json={"message": "hi"})
    assert r.status_code == 202, r.text
    cfg = json.loads(_wait_file(env_file))
    assert cfg["permission"]["bash"] == "deny"
