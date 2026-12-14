"""pytest 共通設定。

RunQueue のクラス変数（作成 run の追跡・確保スレッド・pid→スレッド対応）は
プロセス全体で共有されるため、テスト間で漏れると「先行テストが確保した
スレッドID」が後続テストの pending exec_policy 束縛を妨げる。
各テストの開始前に必ず初期化する。
"""

import pytest

from agent_inbox_bridge.adapters import ReplyDispatcher


@pytest.fixture(autouse=True)
def _reset_run_queue_state():
    def _clear() -> None:
        with ReplyDispatcher._lock:
            ReplyDispatcher._created_runs.clear()
            ReplyDispatcher._created_claimed.clear()
            ReplyDispatcher._created_pid_thread.clear()
            ReplyDispatcher._created_pid_thread_ts.clear()
            ReplyDispatcher._created_failed.clear()
            # B102: adopted run の終了記録済み pid（テスト間で漏らさない）
            ReplyDispatcher._adopted_exit_recorded.clear()

    _clear()
    yield
    _clear()
