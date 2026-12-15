"""B75: cancel の pgrep フォールバックが無関係なプロセスを殺す問題の回帰テスト。

`ReplyDispatcher.cancel()` は in-memory の proc を止められない時
`pgrep -f <external_id>` にフォールバックするが、外部ID文字列を cmdline に
含むだけのシェル（検証スクリプトや `opencode session delete <id>`）も SIGTERM
していた（2026-12-12 に実作業シェルが死亡）。argv が agent バイナリらしくない
プロセスは対象外にした。
"""

import os
import sys
import time
from typing import Literal

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

SID = "scope75sid"


@pytest.fixture(autouse=True)
def _clean_state():
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    getattr(ReplyDispatcher, "_cancelling", {}).clear()
    ReplyDispatcher._active_procs.clear()
    ReplyDispatcher._runs.clear()
    ReplyDispatcher._last_runs.clear()
    yield
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    getattr(ReplyDispatcher, "_cancelling", {}).clear()
    ReplyDispatcher._active_procs.clear()
    ReplyDispatcher._runs.clear()
    ReplyDispatcher._last_runs.clear()


def _thread(
    agent: Literal["hermes", "agy", "opencode"] = "hermes", sid: str = SID
) -> ThreadSummary:
    return ThreadSummary(
        id=f"{agent}:{sid}",
        agent=agent,
        external_id=sid,
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _fake_cli(tmp_path, name: str, sleep_s: float = 60.0) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\nsleep {sleep_s}\n")
    path.chmod(0o755)
    return str(path)


def _wait_dead(proc, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return proc.poll() is not None


def _kill(*procs):
    for proc in procs:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def test_unrelated_process_survives_pgrep_fallback(tmp_path):
    """ID を argv に含むだけの無関係プロセスは殺さない（本命の agent は殺す）。"""
    import subprocess

    fake_agent = subprocess.Popen([_fake_cli(tmp_path, "hermes"), "chat", "--resume", SID])
    bystander = subprocess.Popen(["/bin/sh", "-c", "sleep 60", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher.cancel(_thread()) is True
        assert _wait_dead(fake_agent) is True
        time.sleep(0.3)
        assert bystander.poll() is None, "unrelated shell holding the session id was killed"
    finally:
        _kill(fake_agent, bystander)


def test_no_agent_process_means_not_cancelled(tmp_path):
    """agent のプロセスが1本も無ければ cancelled=False（「止めた」と嘘をつかない）。"""
    import subprocess

    bystander = subprocess.Popen(["/bin/sh", "-c", "sleep 60", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher.cancel(_thread()) is False
        time.sleep(0.3)
        assert bystander.poll() is None
    finally:
        _kill(bystander)


def test_helper_rejects_shell_wrapper_mentioning_id(tmp_path):
    """`sh -c '... opencode session delete <id>'` のような包みは agent と判定しない。"""
    import subprocess

    wrapper = subprocess.Popen(["/bin/sh", "-c", "sleep 60", f"opencode session delete {SID}"])
    real = subprocess.Popen([_fake_cli(tmp_path, "opencode"), "run", "--session", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher._looks_like_agent_process(wrapper.pid, "opencode", SID) is False
        assert ReplyDispatcher._looks_like_agent_process(real.pid, "opencode", SID) is True
    finally:
        _kill(wrapper, real)


def test_helper_accepts_derived_binary_names(tmp_path, monkeypatch):
    """hermes-inbox-shim のような派生名も agent と判定する（実際の HERMES_BIN）。"""
    import subprocess

    shim = _fake_cli(tmp_path, "hermes-inbox-shim")
    monkeypatch.setenv("HERMES_BIN", shim)
    proc = subprocess.Popen([shim, "chat", "--resume", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher._looks_like_agent_process(proc.pid, "hermes", SID) is True
    finally:
        _kill(proc)


def test_helper_requires_agent_match_not_just_any_agent_name(tmp_path):
    """別 agent のバイナリを持つプロセスは対象外（agy の cancel で hermes を殺さない）。"""
    import subprocess

    proc = subprocess.Popen([_fake_cli(tmp_path, "hermes"), "chat", "--resume", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher._looks_like_agent_process(proc.pid, "agy", SID) is False
    finally:
        _kill(proc)


# ---- B205: 同じバイナリの保守サブコマンドを run と誤認しない -------------------


def test_direct_maintenance_subcommand_survives_pgrep_fallback(tmp_path):
    """直接起動した `opencode session delete <sid>` は cancel で殺されない（B205）。

    B75 は basename と ID 包含だけを見たため、この argv を run と誤認して SIGTERM し、
    adopted として偽の完了 run まで記録していた（実測: exit_code=-15 / cancelled=true）。
    """
    import subprocess

    fake_opencode = _fake_cli(tmp_path, "opencode")
    bystander = subprocess.Popen([fake_opencode, "session", "delete", SID])
    real = subprocess.Popen([fake_opencode, "run", "--session", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher.cancel(_thread("opencode")) is True
        assert _wait_dead(real) is True
        time.sleep(0.3)
        assert bystander.poll() is None, "opencode maintenance subcommand was killed"
    finally:
        _kill(bystander, real)


@pytest.mark.parametrize(
    "agent,argv,expected",
    [
        ("opencode", ["opencode", "run", "--session", SID], True),
        ("opencode", ["opencode", "session", "delete", SID], False),
        ("hermes", ["hermes", "chat", "--resume", SID], True),
        ("hermes", ["hermes", "sessions", "show", SID], False),
        ("agy", ["agy", "--conversation", SID], True),
        ("agy", ["agy", "--print=hi", SID], True),
        ("agy", ["agy", "sessions", SID], False),
        ("unknown", ["unknown", "chat", SID], False),
    ],
)
def test_run_shape_gate(agent, argv, expected):
    """run の起動形（サブコマンド/フラグ）まで一致する argv だけを agent の run と見なす。"""
    assert ReplyDispatcher._cmdline_matches_agent(argv, agent, SID) is expected
