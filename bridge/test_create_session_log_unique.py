"""B194: 初回プロンプト(create_session)のログファイル名が秒精度で衝突する（N1/N2）。

`create_session` のログ名は `new_{agent}_{epoch秒}.log` だったため、同じ秒に2件の
新規セッションを作成すると（連打・複数端末・並列リクエスト）、別スレッドの初回
プロンプトが同じログファイルへ追記されていた。`/threads/{id}/run` の tail は
その混ざったログを読むので、実行カードに他スレッドの出力が出て、終了 run の
記録（ログのパス）も2スレッドで同じものを指す。

修正: ログ名に一意な接尾辞（uuid 8桁）を付け、作成ごとに別ファイルにする。
"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge import adapters as _adapters  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402


class _FrozenTime:
    """create_session のログ名と started_at を同じ秒に固定する。"""

    def __init__(self, real_module, fixed_epoch):
        self._real = real_module
        self._fixed_epoch = fixed_epoch

    def time(self):
        return self._fixed_epoch

    def __getattr__(self, name):
        return getattr(self._real, name)


def _reset_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        ReplyDispatcher._cancelling_pid.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._create_policy_info.clear()
    ReplyDispatcher._store = None


@pytest.fixture(autouse=True)
def _clean_memory():
    _reset_memory()
    yield
    time.sleep(0.05)
    _reset_memory()


def _fake_hermes(tmp_path) -> str:
    path = tmp_path / "fake_hermes.sh"
    # argv: <bin> chat --query-file <tmp> --oneshot ... → $3 がプロンプトファイル
    path.write_text(
        "#!/usr/bin/env bash\n"
        "sleep 0.3\n"
        "echo OUTPUT-START\n"
        "cat \"$3\"\n"
        "echo \"\"\n"
        "echo OUTPUT-END\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_two_creates_in_same_second_get_separate_log_files(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(log_dir))
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path))
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "hermes_state.db"))
    monkeypatch.setattr(_adapters, "time", _FrozenTime(time, 1797349605.0))

    pid1 = ReplyDispatcher.create_session("hermes", "PROMPT-ALPHA", exec_policy="yolo")
    pid2 = ReplyDispatcher.create_session("hermes", "PROMPT-BETA", exec_policy="yolo")

    with ReplyDispatcher._lock:
        log1 = ReplyDispatcher._created_runs[pid1]["log_path"]
        log2 = ReplyDispatcher._created_runs[pid2]["log_path"]

    assert log1 != log2, "same-second creates shared one log file"
    assert os.path.isfile(log1) and os.path.isfile(log2)

    # 両方の run が終わるまで待つ（fake hermes は 0.3s で終了）
    assert _wait_for(
        lambda: "OUTPUT-END" in open(log1, encoding="utf-8").read()
        and "OUTPUT-END" in open(log2, encoding="utf-8").read()
    )

    text1 = open(log1, encoding="utf-8").read()
    text2 = open(log2, encoding="utf-8").read()
    assert "PROMPT-ALPHA" in text1 and "PROMPT-BETA" not in text1
    assert "PROMPT-BETA" in text2 and "PROMPT-ALPHA" not in text2
    assert text1.count("create_session hermes") == 1
    assert text2.count("create_session hermes") == 1
    assert len([n for n in os.listdir(log_dir) if n.startswith("new_hermes_")]) == 2


def test_create_session_log_name_keeps_agent_and_timestamp_prefix(tmp_path, monkeypatch):
    """一意接尾辞を足しても既存の命名（エージェント名と秒）は維持する。"""
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(log_dir))
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path))
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "hermes_state.db"))
    monkeypatch.setattr(_adapters, "time", _FrozenTime(time, 1797349605.0))

    pid = ReplyDispatcher.create_session("hermes", "PROMPT-ONE", exec_policy="yolo")
    with ReplyDispatcher._lock:
        log_path = ReplyDispatcher._created_runs[pid]["log_path"]
    name = os.path.basename(log_path)
    assert name.startswith("new_hermes_1797349605_")
    assert name.endswith(".log")
    # 秒の後ろに一意な接尾辞（8桁hex）がある
    suffix = name[len("new_hermes_1797349605_") : -len(".log")]
    assert len(suffix) == 8 and all(c in "0123456789abcdef" for c in suffix)
