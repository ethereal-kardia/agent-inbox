"""cycle 85 / B133: thread_states のオーバーレイを DB 版つきでメモ化する。

背景（実DBコピー・in-process 実測 2026-12-15）:
  アプリは20秒ごとに `GET /threads?limit=150` `/stats` `/labels` を叩く。3つとも冒頭で
  `get_all_thread_states()`（357行を読み捨て・json.loads 357回・dict 構築）を払い、
  1リクエストあたり p50 1.20ms ＝1リフレッシュで約 3.6ms を、DB が1バイトも変わらない
  ポーリングでも毎回払っていた。B128/B130/B132（adapters.py）と同じく「DB と WAL の版」を
  キーにプロセス内へ保持し、版が変わった時だけ SQL を引き直す。

このファイルで固定する不変条件:
  1. 同じ DB 版のままなら2回目以降は SQL を引き直さない（呼び出し回数で固定）
  2. リフレッシュ1回（/threads + /stats + /labels）でオーバーレイの読み直しは1回だけ
  3. 状態を書き換えたら即座に反映される（API 経由の PATCH ／ 外部プロセスの直書き）
  4. 返り値のトップレベル dict はコピー（呼び出し側の変更がキャッシュを壊さない）
  5. DB パスが違えばキャッシュは混ざらない
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import state_store as S  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _clean_states_cache():
    S.clear_thread_states_cache()
    yield
    S.clear_thread_states_cache()


def _state() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _spy_query(monkeypatch) -> dict:
    """`_query_all_thread_states`（実 SQL）の呼び出し回数を数える。"""
    calls = {"n": 0}
    real = StateStore._query_all_thread_states

    def spy(self):
        calls["n"] += 1
        return real(self)

    monkeypatch.setattr(StateStore, "_query_all_thread_states", spy)
    return calls


def test_second_call_does_not_requery_sql(client, monkeypatch):
    """2回目以降は DB を読み直さない（キャッシュヒット）。"""
    store = _state()
    headers = _get_auth_headers(client)
    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"pinned": True, "labels": ["work"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    calls = _spy_query(monkeypatch)
    first = store.get_all_thread_states()
    second = store.get_all_thread_states()
    third = store.get_all_thread_states()

    assert calls["n"] == 1
    assert first == second == third
    assert first["hermes:h1"]["pinned"] is True
    assert first["hermes:h1"]["labels"] == ["work"]


def test_one_refresh_reads_overlay_once(client, monkeypatch):
    """アプリの1リフレッシュ（一覧＋stats＋labels）でオーバーレイの SQL は1回だけ。"""
    headers = _get_auth_headers(client)
    # キャッシュを温めてから数える。事前に1回 GET して認証の last_seen_at 更新
    # （state DB への書き込み＝版の変化）を済ませておく（初回認証で1回だけ書く）。
    r = client.get("/api/v1/stats", headers=headers)
    assert r.status_code == 200, r.text
    calls = _spy_query(monkeypatch)

    for path in (
        "/api/v1/threads?limit=150&include_archived=true",
        "/api/v1/stats",
        "/api/v1/labels",
    ):
        r = client.get(path, headers=headers)
        assert r.status_code == 200, (path, r.text)

    assert calls["n"] == 0  # 3リクエストともメモ化ヒット

    # DB が1回書き換わった後の1リフレッシュ＝読み直しは1回で済む
    r = client.patch("/api/v1/threads/hermes:h1/state", json={"unread": False}, headers=headers)
    assert r.status_code == 200, r.text
    for path in (
        "/api/v1/threads?limit=150&include_archived=true",
        "/api/v1/stats",
        "/api/v1/labels",
    ):
        r = client.get(path, headers=headers)
        assert r.status_code == 200, (path, r.text)
    assert calls["n"] == 1


def test_api_patch_is_visible_immediately(client):
    """PATCH 直後の一覧/stats/labels に新しい状態が反映される（古い値を返さない）。"""
    headers = _get_auth_headers(client)
    before = client.get("/api/v1/stats", headers=headers).json()
    assert before["pinned"] == 0

    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"pinned": True, "labels": ["urgent"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    stats = client.get("/api/v1/stats", headers=headers).json()
    assert stats["pinned"] == 1
    labels = {i["name"]: i["count"] for i in client.get("/api/v1/labels", headers=headers).json()["labels"]}
    assert labels.get("urgent") == 1
    listed = client.get("/api/v1/threads?limit=150&include_archived=true", headers=headers).json()
    item = next(t for t in listed["items"] if t["id"] == "hermes:h1")
    assert item["pinned"] is True
    assert item["labels"] == ["urgent"]


def test_external_writer_invalidates_cache(client):
    """別プロセス相当（素の sqlite3 接続）の書き込みも反映される。"""
    store = _state()
    assert "agy:external" not in store.get_all_thread_states()

    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        conn.execute(
            "INSERT INTO thread_states (thread_id, unread, starred, archived, labels_json,"
            " updated_at, pinned, custom_title, note, snooze_until, exec_policy)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("agy:external", None, None, 1, '["ext"]', time.time(), 0, None, None, None, "standard"),
        )
        conn.commit()
    finally:
        conn.close()

    states = store.get_all_thread_states()
    assert states["agy:external"]["archived"] is True
    assert states["agy:external"]["labels"] == ["ext"]
    assert states["agy:external"]["exec_policy"] == "standard"


def test_returned_dict_is_a_copy(client):
    """呼び出し側が返り値を書き換えても内部キャッシュは汚れない。"""
    store = _state()
    headers = _get_auth_headers(client)
    r = client.patch("/api/v1/threads/hermes:h1/state", json={"unread": False}, headers=headers)
    assert r.status_code == 200, r.text
    first = store.get_all_thread_states()
    assert "hermes:h1" in first
    first["injected"] = {"unread": True}
    first.pop("hermes:h1", None)

    second = store.get_all_thread_states()
    assert "injected" not in second
    assert "hermes:h1" in second


def test_separate_db_paths_do_not_share_cache(client, tmp_path):
    """DB パスが違えば別エントリ（別 DB の状態が混ざらない）。"""
    other = StateStore(str(tmp_path / "other_state.db"))
    conn = sqlite3.connect(str(tmp_path / "other_state.db"))
    try:
        conn.execute(
            "INSERT INTO thread_states (thread_id, unread, starred, archived, labels_json,"
            " updated_at, pinned, custom_title, note, snooze_until, exec_policy)"
            " VALUES ('hermes:other', 1, NULL, 0, NULL, ?, 0, NULL, NULL, NULL, 'yolo')",
            (time.time(),),
        )
        conn.commit()
    finally:
        conn.close()

    main_states = _state().get_all_thread_states()
    other_states = other.get_all_thread_states()
    assert "hermes:other" not in main_states
    assert other_states["hermes:other"]["unread"] is True


def test_wal_connection_churn_does_not_invalidate_cache(client, monkeypatch):
    """WAL モードでも「接続の開閉で 0 バイトの -wal が消える」だけでミスしない。

    本番の state DB は WAL モードで、StateStore はリクエストごとに接続を開閉する。
    0 バイトの `-wal` の有無を版の変化と誤認すると毎リクエストで SQL を引き直し、
    このパッチの効果が丸ごと消える（実測: 26/27 回ミス）。実書き込みは検出し続ける。
    """
    db = os.environ["AGENT_INBOX_STATE_DB"]
    _state()  # テーブル作成（初回 StateStore 構築）を先に済ませる
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() == "wal"
        conn.execute(
            "INSERT OR REPLACE INTO thread_states (thread_id, unread, starred, archived,"
            " labels_json, updated_at, pinned, custom_title, note, snooze_until, exec_policy)"
            " VALUES ('hermes:wal', 1, NULL, 0, NULL, ?, 0, NULL, NULL, NULL, 'yolo')",
            (time.time(),),
        )
        conn.commit()
    finally:
        conn.close()

    calls = _spy_query(monkeypatch)
    # リクエストごとに新しい StateStore を開閉しても SQL は1回だけ
    for _ in range(5):
        states = StateStore(db).get_all_thread_states()
        assert states["hermes:wal"]["unread"] is True
    assert calls["n"] == 1

    # 実書き込み（WAL にフレームが載る）はちゃんと検出する
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE thread_states SET unread = 0 WHERE thread_id = 'hermes:wal'")
        conn.commit()
    finally:
        conn.close()
    assert StateStore(db).get_all_thread_states()["hermes:wal"]["unread"] is False
    assert calls["n"] == 2
