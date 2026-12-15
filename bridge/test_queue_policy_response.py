"""継続モード(N3): キュー経由の dispatch も実効ポリシーを API レスポンスに返す。

B47 で /reply と B160 で POST /threads は「要求ポリシー / 実効ポリシー /
降格 note」を返すようになったが、POST /queue は空いていて即時 dispatch に
なった場合も（B107 の 409→キュー投入の通常経路）何も返していなかった。
agy/opencode の standard は readonly に降格されるので、アプリは「標準のつもりが
読取専用で走った」ことをレスポンスから判別できない。実 argv は正しいのに
レスポンスだけ抜けている状態を、偽バイナリの argv と合わせて固定する。
"""

import os
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402


def _fake_bin(tmp_path, name: str) -> str:
    """argv を ARGV_OUT に記録して即終了する偽バイナリ。"""
    path = tmp_path / f"fake_{name}.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$@" >> "$ARGV_OUT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _fake_slow_bin(tmp_path, name: str) -> str:
    path = tmp_path / f"slow_{name}.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$@" >> "$ARGV_OUT"\n'
        "sleep 0.4\n"
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _argv(argv_file: str, timeout: float = 5.0) -> list[str]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(argv_file) and os.path.getsize(argv_file) > 0:
            return [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
        time.sleep(0.02)
    raise AssertionError(f"argv was not recorded: {argv_file}")


def test_queue_immediate_dispatch_reports_policy_downgrade(client, tmp_path, monkeypatch):
    """空いているスレッドへの POST /queue（即時 dispatch）も降格をレスポンスに返す。"""
    headers = _get_auth_headers(client)
    argv_file = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("AGY_BIN", _fake_bin(tmp_path, "agy"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    p = client.patch("/api/v1/threads/agy:a1/state", headers=headers, json={"exec_policy": "standard"})
    assert p.status_code == 200

    r = client.post("/api/v1/threads/agy:a1/queue", headers=headers, json={"message": "check"})
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "dispatched"
    assert body["requested_exec_policy"] == "standard"
    assert body["exec_policy"] == "readonly"
    assert "downgraded to readonly" in (body["policy_note"] or "")

    argv = _argv(argv_file)
    assert "--mode" in argv and "plan" in argv
    assert "--dangerously-skip-permissions" not in argv


def test_queue_add_while_running_reports_requested_only(client, tmp_path, monkeypatch):
    """実行中に積んだ項目は「まだ dispatch していない」ので要求値だけ返す。"""
    headers = _get_auth_headers(client)
    argv_file = str(tmp_path / "argv.txt")
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", _fake_slow_bin(tmp_path, "hermes"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    p = client.patch("/api/v1/threads/hermes:h1/state", headers=headers, json={"exec_policy": "readonly"})
    assert p.status_code == 200

    r1 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "m1"})
    assert r1.status_code == 202
    assert ReplyDispatcher.is_running("hermes:h1")

    r2 = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "m2"})
    assert r2.status_code == 202
    body = r2.json()
    assert body["status"] == "queued"
    assert body["requested_exec_policy"] == "readonly"
    assert body["exec_policy"] is None

    RunQueue.reset()
