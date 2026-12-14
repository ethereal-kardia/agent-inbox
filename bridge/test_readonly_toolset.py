"""B122: readonly ポリシーの hermes ツールセットが「起動できる」ことを固定する。

実測（2026-12-14・実際の hermes v0.23.1）: `-t web,search,vision,session_search,todo`
を渡すと、モデルが画像非対応のとき hermes は起動時検証で
`invalid_params (toolsets: not available on this surface: vision_analyze)` を返し、
**run ごと起動失敗**する（本文はモデルに届かない）。readonly スレッドの返信が
全滅していた。ツールセットに vision を戻す変更をここで止める。
"""

import os
import re
import stat
import sys
import time
from typing import Literal, cast

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    HERMES_READONLY_TOOLSETS,
    ReplyDispatcher,
    resolve_exec_flags,
)
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

# 書き込み・実行ができるツールセット（readonly に入っていてはいけない）
WRITE_CAPABLE_TOOLSETS = {"terminal", "file", "shell", "exec", "skills", "browser"}


def _toolsets() -> list[str]:
    return [part.strip() for part in HERMES_READONLY_TOOLSETS.split(",")]


def _fake_bin(tmp_path, name: str, argv_out: str) -> str:
    path = tmp_path / f"fake_ro_{name}.sh"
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


def _set_bins(tmp_path, monkeypatch, argv_file: str) -> None:
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("HERMES_BIN", _fake_bin(tmp_path, "hermes", argv_file))


def _make_thread(exec_policy: str = "readonly") -> ThreadSummary:
    return ThreadSummary(
        id="hermes:h122",
        agent="hermes",
        external_id="h122",
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy=cast(Literal["yolo", "standard", "readonly"], exec_policy),
    )


def test_readonly_toolsets_do_not_include_vision():
    """vision はモデル依存で run ごと起動失敗するので readonly に入れない（B122）。"""
    assert "vision" not in _toolsets()


def test_readonly_toolsets_are_clean_toolset_names():
    toolsets = _toolsets()
    assert toolsets, "readonly toolset must not be empty"
    assert len(toolsets) == len(set(toolsets)), f"duplicate toolsets: {toolsets}"
    for name in toolsets:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), f"bad toolset token: {name!r}"
    # 文字列そのものに空白や空要素を残さない（argv がそのまま渡る）
    assert HERMES_READONLY_TOOLSETS == ",".join(toolsets)


def test_readonly_toolsets_exclude_write_and_exec_surfaces():
    assert not (set(_toolsets()) & WRITE_CAPABLE_TOOLSETS)


def test_resolve_exec_flags_readonly_uses_the_readonly_constant():
    effective, note, flags = resolve_exec_flags("hermes", "readonly")
    assert (effective, note) == ("readonly", "")
    assert flags == ["-t", HERMES_READONLY_TOOLSETS]
    assert "--yolo" not in flags


def test_readonly_reply_argv_passes_the_clean_toolset(tmp_path, monkeypatch):
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)
    thread = _make_thread()

    pid = ReplyDispatcher.dispatch(thread, "hello")
    assert pid > 0
    argv = _wait_argv(argv_file)
    assert "-t" in argv
    assert argv[argv.index("-t") + 1] == HERMES_READONLY_TOOLSETS
    assert "--yolo" not in argv
    assert "vision" not in argv[argv.index("-t") + 1]


def test_readonly_create_session_argv_passes_the_clean_toolset(tmp_path, monkeypatch):
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)

    pid = ReplyDispatcher.create_session("hermes", "hello", exec_policy="readonly")
    assert pid > 0
    argv = _wait_argv(argv_file)
    assert "--oneshot" in argv
    assert argv[argv.index("-t") + 1] == HERMES_READONLY_TOOLSETS
    assert "--yolo" not in argv
    assert "vision" not in argv[argv.index("-t") + 1]


def test_readonly_thread_reply_via_api_keeps_clean_toolset(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    argv_file = str(tmp_path / "argv.txt")
    _set_bins(tmp_path, monkeypatch, argv_file)
    thread = _make_thread()

    # 実際の /reply 経路（state 反映 → dispatch_now）を通す
    monkeypatch.setattr(
        "agent_inbox_bridge.main._find_thread", lambda thread_id: thread
    )
    r = client.post(
        "/api/v1/threads/hermes:h122/reply",
        headers=headers,
        json={"message": "hello"},
    )
    assert r.status_code == 202, r.text
    argv = _wait_argv(argv_file)
    assert "vision" not in argv[argv.index("-t") + 1]
    assert "--yolo" not in argv


@pytest.mark.parametrize("policy", ["yolo", "standard"])
def test_other_policies_are_untouched(policy):
    """readonly 以外のツールセット argv はこの修正で変わらない。"""
    _effective, _note, flags = resolve_exec_flags("hermes", policy)
    assert "-t" not in flags
