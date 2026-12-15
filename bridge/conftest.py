"""pytest 共通設定。

1. RunQueue のクラス変数（作成 run の追跡・確保スレッド・pid→スレッド対応）は
   プロセス全体で共有されるため、テスト間で漏れると「先行テストが確保した
   スレッドID」が後続テストの pending exec_policy 束縛を妨げる。各テストの開始前に
   必ず初期化する。
2. 状態DB・検索DBをセッション専用の一時ディレクトリへ隔離する。
   `default_state_db_path()` は env 未設定時にリポジトリ内の本番DB
   (`bridge/bridge_state.db`) へフォールバックするため、env を設定し忘れたテストは
   本番DBへ書いてしまう（実測 2026-12-14: paired_devices 240行中 227行が
   test-device/Android、finished_run_history の 20行が pytest の tmp ログを指していた）。
   ここで import 時点（＝テスト収集より前）に隔離しておき、さらに
   `StateStore` 側でも本番DBを開こうとしたら例外にする（二重の安全弁）。
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from agent_inbox_bridge.adapters import ReplyDispatcher

_REPO_STATE_DB = (Path(__file__).resolve().parent / "bridge_state.db").resolve()


def _isolate_dbs() -> Path:
    """状態DB/検索DBを一時ディレクトリへ向ける（本番DBは絶対に使わない）。"""
    requested = os.environ.get("AGENT_INBOX_STATE_DB")
    if requested and Path(requested).expanduser().resolve() != _REPO_STATE_DB:
        # 明示的に別パス（隔離用のコピー等）を渡された場合はそれを尊重する
        # （このディレクトリは呼び出し側のものなので消さない）
        return Path(requested).expanduser().resolve().parent
    tmp_dir = Path(tempfile.mkdtemp(prefix="agent-inbox-pytest-db-"))
    os.environ["AGENT_INBOX_STATE_DB"] = str(tmp_dir / "bridge_state.db")
    os.environ.setdefault("AGENT_INBOX_SEARCH_DB", str(tmp_dir / "search_index.db"))
    os.environ.setdefault("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_dir / "logs"))
    atexit.register(shutil.rmtree, str(tmp_dir), True)
    return tmp_dir


_SESSION_DB_DIR = _isolate_dbs()


@pytest.fixture(scope="session", autouse=True)
def _isolated_state_db_dir():
    """隔離先をテストから参照できるようにする（デバッグ・検証用）。"""
    return _SESSION_DB_DIR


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
            ReplyDispatcher._create_policy_info.clear()

    _clear()
    yield
    _clear()
