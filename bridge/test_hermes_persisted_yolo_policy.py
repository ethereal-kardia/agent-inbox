"""B211: hermes の永続 /yolo フラグがあるスレッドの standard を readonly へ降格する。

hermes は --resume 時に sessions.model_config.yolo_mode=true を読み、承認 bypass を
再武装する（実測: single-query でも git push --force / rm -rf が approved）。standard は
--yolo を外すだけなので、そのセッションでは standard が fail-open になる。
"""

import os
import sqlite3
import stat
import sys
import time
from typing import Literal, cast

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    hermes_session_persisted_yolo,
)
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


def _make_hermes_thread(exec_policy: str, external_id: str = "h1") -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:{external_id}",
        agent=cast(Literal["agy", "hermes", "opencode"], "hermes"),
        external_id=external_id,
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


def _fake_bin(tmp_path) -> tuple[str, str]:
    argv_file = str(tmp_path / "argv.txt")
    path = tmp_path / "fake_hermes.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$@" > "$ARGV_OUT"\n',
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return argv_file, str(path)


def _hermes_db(tmp_path, rows: list[tuple[str, str]]) -> str:
    db = tmp_path / "hermes_state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model_config TEXT)")
    conn.executemany("INSERT INTO sessions (id, model_config) VALUES (?, ?)", rows)
    conn.commit()
    conn.close()
    return str(db)


def _wait_done(thread_id: str, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ReplyDispatcher.is_running(thread_id):
            return
        time.sleep(0.02)
    raise AssertionError(f"run did not finish: {thread_id}")


def test_helper_interprets_persisted_yolo(tmp_path, monkeypatch):
    db = _hermes_db(
        tmp_path,
        [
            ("s-yolo", '{"yolo_mode": true}'),
            ("s-plain", '{"max_iterations": 500}'),
            ("s-broken", "{not json"),
            ("s-list", '["yolo_mode"]'),
        ],
    )
    monkeypatch.setenv("HERMES_STATE_DB", db)
    assert hermes_session_persisted_yolo("s-yolo") is True
    assert hermes_session_persisted_yolo("s-plain") is False
    assert hermes_session_persisted_yolo("s-broken") is False
    assert hermes_session_persisted_yolo("s-list") is False
    assert hermes_session_persisted_yolo("missing") is False
    assert hermes_session_persisted_yolo("") is False

    # 旧スキーマ（model_config 列なし）は bypass 不可なので False
    old = tmp_path / "old_hermes.db"
    conn = sqlite3.connect(old)
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO sessions (id, title) VALUES ('h1', 't')")
    conn.commit()
    conn.close()
    monkeypatch.setenv("HERMES_STATE_DB", str(old))
    assert hermes_session_persisted_yolo("h1") is False

    # DB ファイルが無い → False
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing.db"))
    assert hermes_session_persisted_yolo("s-yolo") is False


def test_standard_downgrades_to_readonly_when_session_has_persisted_yolo(tmp_path, monkeypatch):
    db = _hermes_db(tmp_path, [("h1", '{"max_iterations": 500, "yolo_mode": true}')])
    monkeypatch.setenv("HERMES_STATE_DB", db)
    argv_file, fake = _fake_bin(tmp_path)
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _make_hermes_thread("standard")
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    pid = ReplyDispatcher.dispatch(thread, "hello")
    assert pid > 0
    _wait_done(thread.id)

    argv = [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
    assert "--yolo" not in argv
    assert "-t" in argv
    assert "-t" in argv and "terminal" not in argv[argv.index("-t") + 1]
    info = ReplyDispatcher.last_policy_info(thread.id)
    assert info["exec_policy"] == "readonly"
    assert info["requested_exec_policy"] == "standard"
    assert "persisted /yolo" in (info["policy_note"] or "")


def test_standard_stays_standard_without_persisted_yolo(tmp_path, monkeypatch):
    db = _hermes_db(tmp_path, [("h2", '{"max_iterations": 500}')])
    monkeypatch.setenv("HERMES_STATE_DB", db)
    argv_file, fake = _fake_bin(tmp_path)
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _make_hermes_thread("standard", external_id="h2")
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    pid = ReplyDispatcher.dispatch(thread, "hello")
    assert pid > 0
    _wait_done(thread.id)

    argv = [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
    assert "--yolo" not in argv
    assert "-t" not in argv
    info = ReplyDispatcher.last_policy_info(thread.id)
    assert info["exec_policy"] == "standard"


def test_explicit_yolo_is_unchanged_by_persisted_flag(tmp_path, monkeypatch):
    db = _hermes_db(tmp_path, [("h3", '{"yolo_mode": true}')])
    monkeypatch.setenv("HERMES_STATE_DB", db)
    argv_file, fake = _fake_bin(tmp_path)
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _make_hermes_thread("yolo", external_id="h3")
    ReplyDispatcher._active_procs.pop(thread.id, None)
    ReplyDispatcher._runs.pop(thread.id, None)
    pid = ReplyDispatcher.dispatch(thread, "hello")
    assert pid > 0
    _wait_done(thread.id)

    argv = [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
    assert "--yolo" in argv
    assert ReplyDispatcher.last_policy_info(thread.id)["exec_policy"] == "yolo"
