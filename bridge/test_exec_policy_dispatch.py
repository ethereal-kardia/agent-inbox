"""B47: dispatch が exec_policy に応じた実 argv を渡すことを偽バイナリで固定する。"""

import os
import stat
import sys
import time
from typing import Literal, cast

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, resolve_exec_flags  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


def _make_thread(agent: str, exec_policy: str) -> ThreadSummary:
    ext = {"hermes": "h1", "agy": "a1", "opencode": "o1"}[agent]
    return ThreadSummary(
        id=f"{agent}:{ext}",
        agent=cast(Literal["agy", "hermes", "opencode"], agent),
        external_id=ext,
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-12T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy=cast(Literal["yolo", "standard", "readonly"], exec_policy),
    )


def _fake_bin(tmp_path, name: str, argv_out: str) -> str:
    path = tmp_path / f"fake_{name}.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$@" > "$ARGV_OUT"\n',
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


def test_resolve_exec_flags_table():
    # yolo は現行フラグそのまま
    assert resolve_exec_flags("hermes", "yolo") == ("yolo", "", ["--yolo"])
    assert resolve_exec_flags("agy", "yolo") == ("yolo", "", ["--dangerously-skip-permissions"])
    assert resolve_exec_flags("opencode", "yolo") == ("yolo", "", ["--auto"])

    # 未指定・空は yolo にフォールバック（既存挙動を壊さない）
    assert resolve_exec_flags("hermes", None)[0] == "yolo"
    assert resolve_exec_flags("hermes", "")[0] == "yolo"
    # B204: 解釈できない未知値は fail-closed で readonly（B191 の保存値と同じ方針）
    assert resolve_exec_flags("hermes", "godmode")[0] == "readonly"

    # hermes standard は --yolo を外すだけ（single-query 承認ゲートが危険コマンドを拒否）
    assert resolve_exec_flags("hermes", "standard") == ("standard", "", [])
    # hermes readonly は terminal/file を含まないツールセット
    eff, note, flags = resolve_exec_flags("hermes", "readonly")
    assert eff == "readonly" and note == ""
    assert flags[0] == "-t" and "terminal" not in flags[1] and "file" not in flags[1]

    # agy/opencode は deny 手段が無いので standard を readonly へ降格し note を残す
    for agent, marker in (("agy", "--mode"), ("opencode", "--agent")):
        eff, note, flags = resolve_exec_flags(agent, "standard")
        assert eff == "readonly"
        assert "downgraded to readonly" in note
        assert marker in flags
        assert resolve_exec_flags(agent, "readonly") == ("readonly", "", flags)


@pytest.mark.parametrize(
    "agent,policy,expected_present,expected_absent,effective",
    [
        ("hermes", "yolo", ["--yolo"], [], "yolo"),
        ("hermes", "standard", [], ["--yolo"], "standard"),
        ("hermes", "readonly", ["-t", "web,search,session_search,todo"], ["--yolo"], "readonly"),
        ("agy", "yolo", ["--dangerously-skip-permissions"], ["--mode", "plan"], "yolo"),
        ("agy", "standard", ["--mode", "plan"], ["--dangerously-skip-permissions"], "readonly"),
        ("agy", "readonly", ["--mode", "plan"], ["--dangerously-skip-permissions"], "readonly"),
        ("opencode", "yolo", ["--auto"], ["--agent", "plan"], "yolo"),
        ("opencode", "standard", ["--agent", "plan"], ["--auto"], "readonly"),
        ("opencode", "readonly", ["--agent", "plan"], ["--auto"], "readonly"),
    ],
)
def test_dispatch_argv_follows_policy(tmp_path, monkeypatch, agent, policy, expected_present, expected_absent, effective):
    argv_file = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes", argv_file))
    monkeypatch.setenv("AGY_BIN", _fake_bin(tmp_path, "agy", argv_file))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode", argv_file))

    thread = _make_thread(agent, policy)
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    pid = ReplyDispatcher.dispatch(thread, "hello")
    assert pid > 0

    argv = _wait_argv(argv_file)
    for token in expected_present:
        assert token in argv, (agent, policy, argv)
    for token in expected_absent:
        assert token not in argv, (agent, policy, argv)

    info = ReplyDispatcher.last_policy_info(thread.id)
    assert info["exec_policy"] == effective
    assert info["requested_exec_policy"] == policy

    log_text = open(os.path.join(str(tmp_path / "logs"), f"{agent}_{thread.external_id}.log"), encoding="utf-8").read()
    assert f"policy={effective}" in log_text


def test_unknown_stored_policy_dispatch_fails_closed(client, tmp_path, monkeypatch):
    """DB の状態行に解釈できない exec_policy が入っていても、dispatch は readonly の argv で走る。"""
    import sqlite3

    headers = _get_auth_headers(client)
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO thread_states (thread_id, updated_at, exec_policy) "
        "VALUES ('hermes:h1', ?, 'read_only')",
        (time.time(),),
    )
    conn.commit()
    conn.close()

    argv_file = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes", argv_file))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    reply = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "check"})
    assert reply.status_code == 202
    body = reply.json()
    assert body["exec_policy"] == "readonly"
    assert body["requested_exec_policy"] == "readonly"

    argv = _wait_argv(argv_file)
    assert "-t" in argv
    assert "--yolo" not in argv


def test_reply_api_reports_downgrade(client, tmp_path, monkeypatch):
    """PATCH した exec_policy が reply の実 argv と 202 レスポンスに反映される。"""
    headers = _get_auth_headers(client)
    argv_file = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("AGY_BIN", _fake_bin(tmp_path, "agy", argv_file))
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes", argv_file))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    r = client.patch("/api/v1/threads/agy:a1/state", headers=headers, json={"exec_policy": "standard"})
    assert r.status_code == 200

    reply = client.post("/api/v1/threads/agy:a1/reply", headers=headers, json={"message": "check"})
    assert reply.status_code == 202
    body = reply.json()
    assert body["requested_exec_policy"] == "standard"
    assert body["exec_policy"] == "readonly"
    assert "downgraded to readonly" in body["policy_note"]

    argv = _wait_argv(argv_file)
    assert "--mode" in argv and "plan" in argv
    assert "--dangerously-skip-permissions" not in argv

    # yolo のままのスレッドは従来どおり全権限フラグ
    reply2 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "go"})
    assert reply2.status_code == 202
    assert reply2.json()["exec_policy"] == "yolo"
    argv2: list[str] = []
    deadline = time.time() + 5
    while time.time() < deadline:
        argv2 = [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
        if "--yolo" in argv2:
            break
        time.sleep(0.02)
    assert "--yolo" in argv2
