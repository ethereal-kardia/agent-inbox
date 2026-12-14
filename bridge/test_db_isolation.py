"""pytest が本番DB (`bridge/bridge_state.db`) を汚染しないことの回帰テスト。

実測（2026-12-14）: テストのうち 35 ファイルが `AGENT_INBOX_STATE_DB` を設定して
おらず、`default_state_db_path()` が env 未設定時にリポジトリ内の本番DBへ
フォールバックするため、pytest を1回流すたびに本番 `paired_devices` が増えていた
（240行中 227行が `test-device` / `Android`、`finished_run_history` の 20行が
pytest の tmp ログを指していた）。アプリの「接続端末」にテスト端末が並び、
`finished_run_history` 経由で存在しないスレッドの完了通知まで積まれていた。

対策は二重:
1. `conftest.py` がテスト収集前に状態DB/検索DBを一時ディレクトリへ隔離する
2. `StateStore` が pytest 配下でリポジトリ内の本番DBを開こうとしたら例外にする
"""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import app  # noqa: E402

from agent_inbox_bridge import state_store  # noqa: E402
from agent_inbox_bridge.state_store import (  # noqa: E402
    ProductionStateDbInTestsError,
    StateStore,
    repo_state_db_path,
)


def _read_only_connect(path: Path):
    if not path.exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _devices_named(path: Path, name: str) -> int:
    conn = _read_only_connect(path)
    if conn is None:
        return 0
    try:
        return conn.execute(
            "SELECT COUNT(*) FROM paired_devices WHERE device_name = ?", (name,)
        ).fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def test_session_state_db_is_isolated():
    """conftest が本番DBではなく一時ディレクトリを指している。"""
    configured = os.environ.get("AGENT_INBOX_STATE_DB")
    assert configured, "AGENT_INBOX_STATE_DB must be set by conftest"
    path = Path(configured).expanduser().resolve()
    assert path != repo_state_db_path(), (
        "pytest is pointed at the production state DB: %s" % path
    )


def test_guard_rejects_repo_db_path():
    """本番DBのパスは pytest 配下では開けない（暗黙のフォールバックを止める）。"""
    with pytest.raises(ProductionStateDbInTestsError):
        StateStore(str(repo_state_db_path()))


def test_guard_rejects_relative_repo_path(monkeypatch):
    """cwd からの相対パスでも本番DBなら拒否する（解決後に判定している）。"""
    monkeypatch.chdir(repo_state_db_path().parent)
    with pytest.raises(ProductionStateDbInTestsError):
        StateStore("bridge_state.db")


def test_guard_allows_temp_path(tmp_path):
    """隔離用の一時DBはこれまでどおり開ける。"""
    store = StateStore(str(tmp_path / "state.db"))
    assert Path(store.db_path) == tmp_path / "state.db"
    assert Path(store.db_path).exists()


def test_guard_only_active_under_pytest(monkeypatch, tmp_path):
    """pytest 検出は環境変数とモジュールの両方で行う（片方だけでも検出できる）。"""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    # sys.modules に pytest が居るので検出は継続する
    assert state_store.running_under_pytest() is True

    # 素の python プロセス（pytest 非ロード・PYTEST_CURRENT_TEST 無し）では無効
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    env["AGENT_INBOX_STATE_DB"] = str(tmp_path / "child_state.db")
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "from agent_inbox_bridge.state_store import running_under_pytest;"
            " print(running_under_pytest())",
        ],
        cwd=str(Path(__file__).resolve().parent),
        env=env,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "False"
    # ガードが外れても、明示した一時パスなら普通に開ける
    assert StateStore(str(tmp_path / "state2.db")).db_path == str(tmp_path / "state2.db")


def test_pair_exchange_does_not_write_production_db():
    """ペアリング（端末登録）が本番DBではなく隔離DBに書かれる。"""
    probe_name = "pytest-isolation-probe"
    store = StateStore()
    pair_token, _ = store.create_pair_token()

    client = TestClient(app)
    res = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": pair_token, "device_name": probe_name},
    )
    assert res.status_code == 200

    # 隔離DB（テストが使っているDB）には登録されている
    assert _devices_named(Path(store.db_path), probe_name) == 1
    # 本番DBには1行も増えていない
    assert _devices_named(repo_state_db_path(), probe_name) == 0
