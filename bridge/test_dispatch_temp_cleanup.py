"""B190: dispatch / create_session の Popen 前失敗で一時クエリファイルが残る（N2）。

`ReplyDispatcher.dispatch()` は hermes/opencode のメッセージ本文を一時ファイル
（`agent_inbox_reply_*.txt`）へ書いて CLI に渡すが、ログの open/write
（`log_fp = open(log_path, "a")`）が Popen 失敗時の try/except の外にあった。
そのためログを開けない状況（ログ先頭がディレクトリ・書込不可・ディスク満杯など）では
例外で 503 になるたびに、本文入りの一時ファイルが回収されず残っていた
（実測: 失敗 3 回で 3 ファイル。opencode は開いたハンドルも traceback が残る間は開いたまま）。

修正: Popen に至るまでを try で囲み、失敗時は一時ファイル削除・ハンドル close を行う。
"""

import glob
import os
import stat
import sys
import tempfile
import time
from typing import Any

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge import adapters as _adapters  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

TID_PREFIX = "hermes:cleanup-probe"


def _reset_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        ReplyDispatcher._cancelling_pid.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_claimed.clear()
    ReplyDispatcher._store = None


@pytest.fixture(autouse=True)
def _clean_memory():
    _reset_memory()
    yield
    time.sleep(0.05)
    _reset_memory()


def _fake_bin(tmp_path, name: str) -> str:
    path = tmp_path / f"fake_{name}.sh"
    path.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _thread(agent: Any, tmp_path) -> ThreadSummary:
    return ThreadSummary(
        id=f"{agent}:cleanup-probe",
        agent=agent,
        external_id="sess-cleanup",
        title="t",
        snippet="s",
        status="idle",
        workspace=str(tmp_path),
        updated_at="2026-12-15T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _setup(tmp_path, monkeypatch, log_is_dir: bool):
    """一時ファイル置き場とログ先頭を用意する。log_is_dir=True で open() を失敗させる。"""
    temp_dir = tmp_path / "tmpfiles"
    temp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    if log_is_dir:
        for agent in ("hermes", "opencode"):
            (log_dir / f"{agent}_cleanup-probe.log").mkdir()
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(log_dir))
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes"))
    monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode"))
    return temp_dir


def _open_fds_into(path: str) -> list[str]:
    out = []
    fd_dir = "/proc/self/fd"
    if not os.path.isdir(fd_dir):
        return out
    for entry in os.listdir(fd_dir):
        try:
            target = os.path.realpath(os.path.join(fd_dir, entry))
        except OSError:
            continue
        if target.startswith(str(path)):
            out.append(target)
    return out


@pytest.mark.parametrize("agent", ["hermes", "opencode"])
def test_dispatch_log_failure_leaves_no_temp_query_file(tmp_path, monkeypatch, agent):
    """ログを開けない dispatch 失敗で、本文入りの一時ファイルが残らない。"""
    temp_dir = _setup(tmp_path, monkeypatch, log_is_dir=True)

    errors = []
    for i in range(3):
        with pytest.raises(OSError):
            ReplyDispatcher.dispatch(_thread(agent, tmp_path), f"SECRET-{i}")
        errors.append(sys.exc_info()[1])

    assert errors  # traceback を保持した状態でも確認する
    leftovers = glob.glob(os.path.join(str(temp_dir), "agent_inbox_reply_*"))
    assert leftovers == []
    assert _open_fds_into(str(temp_dir)) == []


@pytest.mark.parametrize("agent", ["hermes", "opencode"])
def test_create_session_log_failure_leaves_no_temp_query_file(tmp_path, monkeypatch, agent):
    """新規セッション作成でも同じ失敗経路で一時ファイルを残さない。"""
    temp_dir = _setup(tmp_path, monkeypatch, log_is_dir=True)
    if agent == "opencode":
        monkeypatch.setenv("OPENCODE_BIN", _fake_bin(tmp_path, "opencode"))
    else:
        monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes"))
    # create_session のログ名は new_{agent}_{epoch秒}_{uuid8}.log（B194）。
    # uuid を固定し、同じ名前のディレクトリを先に置いて open() を失敗させる
    # （実行時刻の揺れを吸収するため前後を広めに覆う）。
    class _FixedUuid:
        hex = "deadbeef"

    monkeypatch.setattr(_adapters.uuid, "uuid4", lambda: _FixedUuid())
    log_dir = tmp_path / "logs"
    now_s = int(time.time())
    for ts in range(now_s - 2, now_s + 10):
        (log_dir / f"new_{agent}_{ts}_deadbeef.log").mkdir()

    with pytest.raises(OSError):
        ReplyDispatcher.create_session(agent, "SECRET create", exec_policy="readonly")

    assert glob.glob(os.path.join(str(temp_dir), "agent_inbox_new_*")) == []
    assert _open_fds_into(str(temp_dir)) == []


def test_dispatch_success_still_runs_and_cleans_temp_file(tmp_path, monkeypatch):
    """正常経路は従来どおり dispatch でき、終了後に一時ファイルが消える。"""
    temp_dir = _setup(tmp_path, monkeypatch, log_is_dir=False)

    pid = ReplyDispatcher.dispatch(_thread("hermes", tmp_path), "hello ok")
    assert pid > 0

    deadline = time.time() + 5.0
    while time.time() < deadline:
        if "hermes:cleanup-probe" not in ReplyDispatcher._active_procs:
            break
        time.sleep(0.05)

    assert glob.glob(os.path.join(str(temp_dir), "agent_inbox_reply_*")) == []
    log_text = (tmp_path / "logs" / "hermes_cleanup-probe.log").read_text(encoding="utf-8")
    assert "dispatch hermes:cleanup-probe" in log_text
