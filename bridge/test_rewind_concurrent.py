"""B156: 同時に2本の rewind が入ると hold ガードが二重に成立し、graceful shutdown とキュー保護が壊れる。

B154 で rewind は「キュー残チェック → hold」をスレッドロック内で原子的に行うように
なり、rewind 中の新規 dispatch は保留される。しかし `hold_if_idle()` は
「既に hold 中か」を見ていなかったため、2本目の rewind（アプリの二度押し・
長時間（最大8秒）のリクエストに対するクライアント側リトライなどで普通に起きる）も
True で通過し、同じ rewind 処理が2重に走っていた。

二次被害:
  - 2本目の cancel が同じ run の「2回目」と判定され（B155）、1本目の SIGTERM を待たずに
    即 SIGKILL する → CLI の graceful shutdown（セッションDBのフラッシュ）を飛ばす。
  - 先に終わった rewind の finally が hold を解除して pending キューを dispatch するため、
    もう1本の rewind がまだ処理中でも新規 run が始まり、切り詰めと競合する（B120/B154 の再発）。

修正: `hold_if_idle()` は同じスレッドロック内で既に hold されている場合も False を返し、
2本目以降の rewind は 409 で即座に拒否される。
"""

import os
import sqlite3
import threading
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_dispatch():
    RunQueue.reset()
    yield
    for thread_id in list(ReplyDispatcher._active_procs):
        proc = ReplyDispatcher._active_procs.pop(thread_id)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), 9)
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    RunQueue.reset()


def _thread() -> ThreadSummary:
    return ThreadSummary(
        id="hermes:h1",
        agent="hermes",
        external_id="h1",
        title="Hermes Task",
        snippet="Server is OK",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=2,
        exec_policy="yolo",
    )


def _ensure_rewind_count(hermes_db: str) -> None:
    con = sqlite3.connect(str(hermes_db))
    try:
        con.execute("ALTER TABLE sessions ADD COLUMN rewind_count INTEGER")
        con.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        con.close()


def _write_signal_fake(tmp_path, marker, *, graceful_wait: float = 0.6, ignore_term: bool = False) -> str:
    """TERM の受信を記録する偽 hermes。ignore_term=False なら猶予後に GRACEFUL-EXIT を書いて終了する。"""
    script = tmp_path / f"fake_hermes_signal_{'ign' if ignore_term else 'grace'}.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import signal, sys, time\n"
        f"marker = {str(marker)!r}\n"
        "def log(s):\n"
        "    with open(marker, 'a', encoding='utf-8') as f:\n"
        "        f.write(s + '\\n')\n"
        "def on_term(signum, frame):\n"
        "    log('TERM')\n"
        f"    if {ignore_term!r}:\n"
        "        return\n"
        f"    time.sleep({graceful_wait!r})\n"
        "    log('GRACEFUL-EXIT')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "log('START')\n"
        "time.sleep(30)\n"
    )
    script.chmod(0o755)
    return str(script)


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _marker_text(marker) -> str:
    try:
        return marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def test_hold_if_idle_rejects_second_holder():
    """既に hold 中のスレッドへ2本目の hold_if_idle は False（原子性の一部）。"""
    t = _thread()
    assert RunQueue.hold_if_idle(t.id) is True
    try:
        assert RunQueue.hold_if_idle(t.id) is False
        assert RunQueue.is_held(t.id) is True
    finally:
        RunQueue.release_dispatch(t.id)
    assert RunQueue.is_held(t.id) is False


def test_concurrent_rewind_second_request_gets_409(client, tmp_path, monkeypatch):
    """1本目の rewind が実行中の間に来た2本目は 409（二重 rewind させない）。"""
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    marker = tmp_path / "signals.txt"
    monkeypatch.setenv(
        "HERMES_BIN", _write_signal_fake(tmp_path, marker, ignore_term=True)
    )
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 1.0)
    headers = _get_auth_headers(client)

    RunQueue.dispatch_now(_thread(), "long running work")
    assert _wait_until(lambda: "START" in _marker_text(marker)), _marker_text(marker)

    results = {}

    def do_rewind(name: str, delay: float):
        time.sleep(delay)
        results[name] = client.post(
            "/api/v1/threads/hermes:h1/rewind",
            headers=headers,
            json={"message_id": "1"},
        )

    first = threading.Thread(target=do_rewind, args=("first", 0.0))
    second = threading.Thread(target=do_rewind, args=("second", 0.35))
    first.start()
    second.start()
    first.join(timeout=15)
    second.join(timeout=15)

    codes = sorted([results["first"].status_code, results["second"].status_code])
    # 修正前: [200, 200]（両方とも切り詰めを実行）。
    # 修正後: 先行 200 / 後発 409（rewind in progress）。
    assert codes == [200, 409], (codes, {k: v.text for k, v in results.items()})
    assert _wait_until(lambda: not ReplyDispatcher.is_running("hermes:h1"))
    assert _wait_until(lambda: not RunQueue.is_held("hermes:h1"))


def test_concurrent_rewind_keeps_graceful_shutdown(client, tmp_path, monkeypatch):
    """2本目の rewind が即 SIGKILL せず、先行 rewind の SIGTERM 猶予で graceful exit する。"""
    hermes_db = os.environ["HERMES_STATE_DB"]
    _ensure_rewind_count(hermes_db)
    marker = tmp_path / "signals_grace.txt"
    monkeypatch.setenv(
        "HERMES_BIN",
        _write_signal_fake(tmp_path, marker, graceful_wait=0.6, ignore_term=False),
    )
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 2.0)
    headers = _get_auth_headers(client)

    RunQueue.dispatch_now(_thread(), "long running work")
    assert _wait_until(lambda: "START" in _marker_text(marker)), _marker_text(marker)

    results = {}

    def do_rewind(name: str, delay: float):
        time.sleep(delay)
        results[name] = client.post(
            "/api/v1/threads/hermes:h1/rewind",
            headers=headers,
            json={"message_id": "1"},
        )

    first = threading.Thread(target=do_rewind, args=("first", 0.0))
    second = threading.Thread(target=do_rewind, args=("second", 0.2))
    first.start()
    assert _wait_until(lambda: "TERM" in _marker_text(marker)), _marker_text(marker)
    second.start()
    first.join(timeout=15)
    second.join(timeout=15)

    # 修正前: 2本目の cancel が同じ pid への2回目となり即 SIGKILL → TERM だけで
    # GRACEFUL-EXIT が書かれない。
    # 修正後: 2本目は 409 でシグナルを送らず、1本目の TERM 猶予で GRACEFUL-EXIT が残る。
    assert results["second"].status_code == 409, results["second"].text
    assert "TERM" in _marker_text(marker)
    assert "GRACEFUL-EXIT" in _marker_text(marker), _marker_text(marker)
    assert results["first"].status_code == 200, results["first"].text
