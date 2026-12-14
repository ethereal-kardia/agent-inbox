"""B138: /stats・/labels の軽量一覧（flags dict）のメモ化の回帰テスト。

背景（2026-12-15 実測・実DBコピー 2768スレッド）:
- `/stats` は直近の最遅エンドポイントで、ハンドラ内 2.14ms のうち 1.37ms が
  `_load_thread_flags()`（hermes 0.70ms / agy 0.40ms / opencode 0.04ms / agent 付け 0.23ms）。
  行は B128 でメモ化されていたのに、行→dict の変換は毎回やり直していた。
- アプリは20秒周期で /threads + /stats + /labels を叩くので、DB が変わっていない回は
  同じ 2768 件の dict を作り直しているだけだった。

ここで固定する不変条件:
1. DB が変わらない間は dict を作り直さない（同一 dict オブジェクトを返す）。
   キャッシュが外れると `is` の比較が落ちる。
2. 返すリストは呼び出し側ごとのコピー（append してもキャッシュが汚れない）。
3. DB が変わったら作り直す（新規スレッドが一覧に載る）。
4. 時間依存なのは hermes の status だけ。120秒窓を外れたら DB 書き込みなしで idle に落ちる
   （逆にキャッシュした running のまま固定されない）。
5. `_load_thread_flags()` は dict を書き換えず（agent はアダプタが載せる）同一オブジェクトを返す。
6. 状態オーバーレイ（thread_states）の変更は flags キャッシュと無関係に即反映される。
"""

import sqlite3
import time

import agent_inbox_bridge.adapters as A
import agent_inbox_bridge.main as M
from agent_inbox_bridge.adapters import AgyAdapter, HermesAdapter, OpenCodeAdapter
from test_bridge import _get_auth_headers, client  # noqa: F401
from test_stats_cheap_path import _add_hermes_session


def test_flags_dicts_reused_when_db_unchanged(client):  # noqa: F811
    """DB が同じなら hermes / agy の flags dict は作り直さない（同一オブジェクト）。"""
    for adapter in (HermesAdapter, AgyAdapter):
        first = adapter.list_thread_flags()
        second = adapter.list_thread_flags()
        assert first, adapter.__name__
        assert first is not second, adapter.__name__  # リストは呼び出しごとのコピー
        assert first[0] is second[0], adapter.__name__  # 中身の dict は共有（作り直さない）
        assert first[0]["agent"] == adapter.__name__.replace("Adapter", "").lower()


def test_flags_list_is_caller_owned(client):  # noqa: F811
    """返すリストを書き換えてもキャッシュが汚れない。"""
    first = HermesAdapter.list_thread_flags()
    n = len(first)
    first.append({"id": "bogus"})
    second = HermesAdapter.list_thread_flags()
    assert len(second) == n
    assert all(f["id"] != "bogus" for f in second)


def test_flags_rebuild_when_db_changes(client):  # noqa: F811
    """DB に新しいスレッドが増えたらキャッシュを外して作り直す。"""
    before = {f["id"] for f in HermesAdapter.list_thread_flags()}
    _add_hermes_session("h_new_flags")
    after = {f["id"] for f in HermesAdapter.list_thread_flags()}
    assert "hermes:h_new_flags" in after
    assert after - before == {"hermes:h_new_flags"}


def test_hermes_running_flag_expires_without_db_write(client, monkeypatch):  # noqa: F811
    """120秒窓を外れた running は DB を書かなくても idle に落ちる（時間依存の再評価）。"""
    base = time.time()
    _add_hermes_session(
        "h_running_win", ended_at=None, last_activity_at=base - 115.0
    )

    def by_id():
        return {f["id"]: f for f in HermesAdapter.list_thread_flags()}

    hit1 = by_id()["hermes:h_running_win"]
    assert hit1["status"] == "running"

    real_time = time.time
    monkeypatch.setattr(A.time, "time", lambda: real_time() + 10.0)
    try:
        flags2 = HermesAdapter.list_thread_flags()
        hit2 = {f["id"]: f for f in flags2}["hermes:h_running_win"]
        assert hit2["status"] == "idle"
        # 共有 dict を書き換えていない（最初の結果は running のまま）
        assert hit1["status"] == "running"
        assert hit1 is not hit2
        # もう一度呼んでも idle のまま（フラグが消える）
        flags3 = HermesAdapter.list_thread_flags()
        hit3 = {f["id"]: f for f in flags3}["hermes:h_running_win"]
        assert hit3["status"] == "idle"
    finally:
        monkeypatch.undo()


def test_load_thread_flags_does_not_mutate_shared_dicts(client):  # noqa: F811
    """_load_thread_flags はアダプタの dict を書き換えずに連結する（行ごとのコピーをしない）。"""
    adapter_flags = HermesAdapter.list_thread_flags()
    loaded = M._load_thread_flags({"hermes"})
    assert loaded
    assert loaded[0] is adapter_flags[0]
    assert set(adapter_flags[0]) == {"id", "agent", "archived", "unread", "starred", "status"}


def test_clear_row_cache_clears_flag_cache(client):  # noqa: F811
    """clear_row_cache() は flags キャッシュも捨てる（テスト・DB差し替えの後始末）。"""
    first = HermesAdapter.list_thread_flags()
    A.clear_row_cache()
    second = HermesAdapter.list_thread_flags()
    assert first[0] is not second[0]


def test_opencode_flags_cached_and_invalidated(tmp_path, monkeypatch):
    """opencode の flags も DB 版つきでメモ化され、DB が変われば作り直される。"""
    db_path = tmp_path / "opencode.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE session (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL DEFAULT 'p1',
            workspace_id TEXT,
            parent_id TEXT,
            slug TEXT NOT NULL DEFAULT '',
            directory TEXT NOT NULL DEFAULT '',
            path TEXT,
            title TEXT NOT NULL DEFAULT '',
            version TEXT NOT NULL DEFAULT '',
            time_archived INTEGER,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        );
        CREATE TABLE part (
            id TEXT PRIMARY KEY,
            message_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        );
        """
    )
    now_ms = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated)"
        " VALUES ('ses_a', NULL, '/tmp/ws', 'a', ?, ?)",
        (now_ms - 1000, now_ms),
    )
    conn.commit()
    conn.close()
    monkeypatch.setenv("OPENCODE_DB", str(db_path))

    first = OpenCodeAdapter.list_thread_flags()
    second = OpenCodeAdapter.list_thread_flags()
    assert [f["id"] for f in first] == ["opencode:ses_a"]
    assert first is not second and first[0] is second[0]

    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated)"
        " VALUES ('ses_b', NULL, '/tmp/ws', 'b', ?, ?)",
        (now_ms, now_ms + 1),
    )
    conn.commit()
    conn.close()
    third = OpenCodeAdapter.list_thread_flags()
    assert sorted(f["id"] for f in third) == ["opencode:ses_a", "opencode:ses_b"]


def test_stats_reflects_state_patch_while_flags_cached(client):  # noqa: F811
    """/stats の flags がキャッシュヒットでも、thread_states の変更は即反映される。"""
    headers = _get_auth_headers(client)
    before = client.get("/api/v1/stats", headers=headers).json()
    again = client.get("/api/v1/stats", headers=headers).json()
    assert before == again

    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"archived": True, "labels": ["work"]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    after = client.get("/api/v1/stats", headers=headers).json()
    assert after["archived"] == before["archived"] + 1
    assert after["active"] == before["active"] - 1

    labels = client.get("/api/v1/labels?include_archived=true", headers=headers).json()["labels"]
    assert {"name": "work", "count": 1} in labels
