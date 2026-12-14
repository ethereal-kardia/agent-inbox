"""B119: 件数系エンドポイント（/stats, /labels）の軽量経路の回帰テスト。

背景:
- `/api/v1/stats` と `/api/v1/labels` は「件数」しか要らないのに `_load_raw_threads()`
  を回していた。これは一覧（`GET /threads`）と同じ全件 SELECT（hermes は
  `visible_message_count` の相関サブクエリ付き、opencode は part 集計）で、
  実DB 2742スレッドで /stats p50 325ms / /labels p50 197ms だった
  （2026-12-14 実測。内訳: hermes 97ms / opencode 52ms / agy 12ms / 状態 8ms）。
  アプリは一覧更新のたびに /threads + /stats + /labels を叩くので同じ全走査を3回払っていた。
- 軽量経路（`list_thread_flags()`）に置き換えるにあたり、数え方が従来と
  1件も変わらないことを「旧アルゴリズム（ThreadSummary + apply_state_override）との
  一致」で固定する。あわせて「/stats と /labels は一覧を組み立てない」という
  不変条件も固定する。
"""

import json
import os
import sqlite3
import time

import pytest

import agent_inbox_bridge.main as M
from agent_inbox_bridge.adapters import AgyAdapter, HermesAdapter, OpenCodeAdapter
from agent_inbox_bridge.models import ThreadStatePatch
from agent_inbox_bridge.state_store import StateStore
from test_bridge import _get_auth_headers, client  # noqa: F401


def _legacy_stats() -> dict:
    """修正前の実装（一覧を組み立てて数える）をそのまま再現した参照実装。

    軽量経路が従来と同じ数字を出すことを確かめるためのオラクル。
    """
    store = M.get_state_store()
    enabled = set(M.get_enabled_agents())
    raw_threads = M._load_raw_threads(enabled)
    overrides = store.get_all_thread_states()

    total = active = archived = unread = pinned = starred = running = snoozed = 0
    by_agent: dict[str, int] = {}
    for raw in raw_threads:
        t = M.apply_state_override(raw, overrides.get(raw.id))
        total += 1
        by_agent[t.agent] = by_agent.get(t.agent, 0) + 1
        if t.archived:
            archived += 1
        else:
            active += 1
            if t.unread:
                unread += 1
            if t.pinned:
                pinned += 1
            if t.starred:
                starred += 1
            if t.status == "running":
                running += 1
            if M._is_snoozed(t.snooze_until):
                snoozed += 1
    return {
        "total": total,
        "active": active,
        "archived": archived,
        "unread": unread,
        "pinned": pinned,
        "starred": starred,
        "running": running,
        "snoozed": snoozed,
        "by_agent": by_agent,
    }


def _legacy_labels(include_archived: bool) -> dict:
    """修正前の /labels をそのまま再現した参照実装（name -> count）。"""
    store = M.get_state_store()
    enabled = set(M.get_enabled_agents())
    raw_threads = M._load_raw_threads(enabled)
    overrides = store.get_all_thread_states()
    counts: dict[str, int] = {}
    for raw in raw_threads:
        t = M.apply_state_override(raw, overrides.get(raw.id))
        if not include_archived and t.archived:
            continue
        for lbl in t.labels or []:
            cleaned = (lbl or "").strip()
            if cleaned:
                counts[cleaned] = counts.get(cleaned, 0) + 1
    return counts


def _hermes_db_path() -> str:
    return os.environ["HERMES_STATE_DB"]


def _add_hermes_session(session_id: str, **overrides) -> None:
    """hermes の sessions 行を1本足す（フィクスチャのスキーマに合わせる）。"""
    row = {
        "id": session_id,
        "display_name": None,
        "title": f"session {session_id}",
        "cwd": "/home/testuser",
        "last_activity_at": time.time() - 600,
        "started_at": time.time() - 700,
        "last_read_at": 1.0,
        "message_count": 1,
        "ended_at": time.time() - 600,
        "archived": 0,
        "pinned": 0,
        "hidden": 0,
        "last_activity_description": "done",
    }
    row.update(overrides)
    conn = sqlite3.connect(_hermes_db_path())
    try:
        conn.execute(
            "INSERT INTO sessions (id, display_name, title, cwd, last_activity_at, started_at,"
            " last_read_at, message_count, ended_at, archived, pinned, hidden,"
            " last_activity_description) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["id"], row["display_name"], row["title"], row["cwd"],
                row["last_activity_at"], row["started_at"], row["last_read_at"],
                row["message_count"], row["ended_at"], row["archived"], row["pinned"],
                row["hidden"], row["last_activity_description"],
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _add_hermes_message(session_id: str, content: str, active: int = 1) -> None:
    conn = sqlite3.connect(_hermes_db_path())
    try:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active)"
            " VALUES (?,?,?,?,?,?)",
            (session_id, "user", content, None, time.time(), active),
        )
        conn.commit()
    finally:
        conn.close()


def _state() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _label_counts(client, include_archived: bool = False) -> dict:
    headers = _get_auth_headers(client)
    r = client.get(f"/api/v1/labels?include_archived={str(include_archived).lower()}", headers=headers)
    assert r.status_code == 200, r.text
    return {item["name"]: item["count"] for item in r.json()["labels"]}


def test_stats_matches_legacy_algorithm_with_overrides(client):
    """/stats の数字が「一覧を組み立てて数える」従来実装と完全一致する。

    - 生の sessions 列（archived / pinned / last_read_at）が効くこと
    - state オーバーレイ（archived / unread / pinned / starred / snooze）が上書きすること
    - archived のスレッドは unread/pinned/starred/snoozed に数えないこと
    """
    # 生の sessions 列を変えたスレッドを足す
    _add_hermes_session("h_arch", archived=1)
    _add_hermes_session("h_pin", pinned=1)
    _add_hermes_session("h_empty", last_read_at=None)  # メッセージ0件 → unread ではない
    _add_hermes_session("h_run", ended_at=None, last_activity_at=time.time())

    # state オーバーレイ（API 経由 = アプリと同じ経路）
    headers = _get_auth_headers(client)
    future = "2999-01-01T00:00:00+00:00"
    patches = {
        "hermes:h1": {"pinned": True, "unread": False, "labels": ["work", "urgent"]},
        "hermes:h_pin": {"starred": True, "labels": ["work"]},
        "hermes:h_arch": {"starred": True, "labels": ["archived-label"]},
        "agy:a1": {"archived": True, "labels": ["work"]},
        "hermes:h_run": {"snooze_until": future},
    }
    for thread_id, patch in patches.items():
        r = client.patch(f"/api/v1/threads/{thread_id}/state", json=patch, headers=headers)
        assert r.status_code == 200, (thread_id, r.text)

    r = client.get("/api/v1/stats", headers=headers)
    assert r.status_code == 200, r.text
    stats = r.json()

    expected = _legacy_stats()
    for key, value in expected.items():
        assert stats[key] == value, (key, stats[key], value, stats)

    # 数字そのものの妥当性（テストが空回りしていないこと）
    assert stats["total"] == 6  # h1 + a1 + h_arch + h_pin + h_empty + h_run
    assert stats["by_agent"] == {"hermes": 5, "agy": 1}
    assert stats["archived"] == 2  # h_arch(生) + agy:a1(state)
    assert stats["active"] == 4
    assert stats["pinned"] == 1  # h1(state)。h_arch は archived なので数えない
    assert stats["starred"] == 1  # h_pin(state)。h_arch は archived なので数えない
    assert stats["running"] == 1  # h_run（sessions.ended_at IS NULL + 直近）
    assert stats["snoozed"] == 1


def test_labels_match_legacy_algorithm(client):
    """/labels の件数が従来実装と一致する（archived の除外も同じ）。"""
    _add_hermes_session("h_arch", archived=1)
    headers = _get_auth_headers(client)
    for thread_id, patch in {
        "hermes:h1": {"labels": ["work", "urgent"]},
        "hermes:h_arch": {"labels": ["work", "archived-label"]},
        "agy:a1": {"labels": ["work"], "archived": True},
    }.items():
        r = client.patch(f"/api/v1/threads/{thread_id}/state", json=patch, headers=headers)
        assert r.status_code == 200, r.text

    assert _label_counts(client) == _legacy_labels(False) == {"work": 1, "urgent": 1}
    assert _label_counts(client, include_archived=True) == _legacy_labels(True) == {
        "work": 3,
        "urgent": 1,
        "archived-label": 1,
    }


def test_stats_ignores_state_rows_for_missing_threads(client):
    """実在しないスレッドの thread_states 行を件数に混ぜない（従来と同じ）。"""
    before = client.get("/api/v1/stats", headers=_get_auth_headers(client)).json()
    _state().update_thread_state(
        "hermes:ghost-thread",
        ThreadStatePatch(archived=False, starred=True, pinned=True, labels=["ghost"]),
    )
    after = client.get("/api/v1/stats", headers=_get_auth_headers(client)).json()
    assert after == before
    assert "ghost" not in _label_counts(client, include_archived=True)


def test_stats_and_labels_do_not_build_thread_summaries(client, monkeypatch):
    """/stats と /labels が一覧（_load_raw_threads）を回さないことを固定する。

    これが壊れると、アプリの1回の更新で同じ全走査を2回（/threads と合わせて3回）
    払う状態に逆戻りする（実測: /stats 325ms / /labels 197ms）。
    """
    def boom(_enabled):
        raise AssertionError("/stats and /labels must not load full thread summaries")

    monkeypatch.setattr(M, "_load_raw_threads", boom)
    headers = _get_auth_headers(client)
    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    assert client.get("/api/v1/labels", headers=headers).status_code == 200


def test_list_thread_flags_matches_get_threads(client):
    """/stats 用の軽量一覧が、一覧と同じ id と同じ生フラグを返す（hermes / agy）。"""
    _add_hermes_session("h_arch", archived=1)
    _add_hermes_session("h_pin", pinned=1)
    _add_hermes_session("h_empty", last_read_at=None)
    _add_hermes_session("h_hidden", hidden=1)  # 一覧に出ないので flags にも出ない
    _add_hermes_message("h_arch", "hello")
    _add_hermes_message("h_pin", "hello")
    _add_hermes_message("h_empty", "   ")  # 空白だけ = 本文なし扱い
    _add_hermes_message("h_hidden", "hello")

    for adapter in (HermesAdapter, AgyAdapter):
        threads = {t.id: t for t in adapter.get_threads()}
        flags = {f["id"]: f for f in adapter.list_thread_flags()}
        assert set(flags) == set(threads), adapter.__name__
        for thread_id, flag in flags.items():
            thread = threads[thread_id]
            assert flag["archived"] == bool(thread.archived), (adapter.__name__, thread_id)
            assert flag["unread"] == bool(thread.unread), (adapter.__name__, thread_id)
            assert flag["starred"] == bool(thread.starred), (adapter.__name__, thread_id)
            assert flag["status"] == thread.status, (adapter.__name__, thread_id)
        # pinned は hermes/agy の一覧では常に False（state だけが持つ）
        assert all(threads[i].pinned is False for i in threads)


def test_opencode_list_thread_flags_matches_get_threads(tmp_path, monkeypatch):
    """opencode の軽量一覧も一覧と同じ id（LIMIT 200・archived 除外・子セッション除外）を返す。"""
    db_path = tmp_path / "opencode.db"
    now_ms = int(time.time() * 1000)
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
    rows = [
        ("ses_a", None, None),
        ("ses_b", None, None),
        ("ses_child", "ses_a", None),
        ("ses_arch", None, now_ms),
    ]
    for sid, parent, archived_at in rows:
        conn.execute(
            "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated,"
            " time_archived) VALUES (?,?,?,?,?,?,?)",
            (sid, parent, "/tmp/ws", f"title {sid}", now_ms - 1000, now_ms, archived_at),
        )
    conn.commit()
    conn.close()

    monkeypatch.setenv("OPENCODE_DB", str(db_path))
    threads = {t.id: t for t in OpenCodeAdapter.get_threads()}
    flags = {f["id"]: f for f in OpenCodeAdapter.list_thread_flags()}
    assert set(flags) == set(threads) == {"opencode:ses_a", "opencode:ses_b"}
    for thread_id, flag in flags.items():
        assert flag == {
            "id": thread_id,
            "agent": "opencode",
            "archived": False,
            "unread": False,
            "starred": False,
            "status": "idle",
        }


def test_stats_counts_hidden_sessions_out(client):
    """一覧に出ない hidden セッションを件数にも入れない。"""
    headers = _get_auth_headers(client)
    before = client.get("/api/v1/stats", headers=headers).json()
    _add_hermes_session("h_hidden", hidden=1)
    after = client.get("/api/v1/stats", headers=headers).json()
    assert after == before
