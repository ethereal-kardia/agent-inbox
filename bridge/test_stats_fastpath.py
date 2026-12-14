"""B134: 件数集計（/stats・/labels）の per-row ループを軽くした回帰テスト。

背景（2026-12-15 実測・in-process・実DB 2763スレッド）:
- `/stats` 4.28ms のうち約 2.3ms は「2763行ぶん `_effective_flag()` を3〜4回、
  `is_running()` を1回呼ぶ」ループそのもの、`/labels` 2.79ms も同じ全行ループだった。
- 状態行（thread_states）は 357 行しか無いので、状態行の無い 2406 行は
  `_effective_flag()` を通さず生値を数える。実行中判定は `_active_procs`/`_adopted`
  のキー（通常 0〜数件）だけを1回で解決する（`running_thread_ids()`）。

ここで固定する不変条件:
1. 出力（total/active/archived/unread/pinned/starred/running/snoozed/by_agent）が
   旧実装（全行で `_effective_flag` + `is_running`）と完全一致する。
2. `/stats` は `is_running()` を「スレッド数ぶん」呼ばない（呼び出し回数で固定）。
3. `/labels` は状態行の無いスレッドで `_effective_flag()` を呼ばない
   （ラベルは thread_states にしか無いので数えるものが無い）。
4. 状態行だけあってスレッドが存在しない id は数えない（従来どおり）。
"""

import time

import pytest

import agent_inbox_bridge.main as M
from agent_inbox_bridge.adapters import ReplyDispatcher


class _FakeStore:
    """`get_all_thread_states()` だけを差し替えるための最小スタブ。"""

    def __init__(self, states: dict):
        self._states = states

    def get_all_thread_states(self) -> dict:
        return dict(self._states)

    # /stats は store をこれ以上触らない（触ったら AttributeError で落ちる）


def _row(thread_id: str, *, agent: str = "hermes", archived=False, unread=False,
         starred=False, status="idle"):
    return {
        "id": thread_id,
        "agent": agent,
        "archived": archived,
        "unread": unread,
        "starred": starred,
        "status": status,
    }


def _reference_stats(rows, overrides) -> dict:
    """旧実装（1行ずつ `_effective_flag` + `is_running`）をそのまま再現したオラクル。"""
    total = active = archived = unread = pinned = starred = running = snoozed = 0
    by_agent: dict[str, int] = {}
    for row in rows:
        thread_id = row["id"]
        state = overrides.get(thread_id)
        total += 1
        by_agent[row["agent"]] = by_agent.get(row["agent"], 0) + 1
        if M._effective_flag(state, "archived", row["archived"]):
            archived += 1
            continue
        active += 1
        if M._effective_flag(state, "unread", row["unread"]):
            unread += 1
        if M._effective_flag(state, "pinned", False):
            pinned += 1
        if M._effective_flag(state, "starred", row["starred"]):
            starred += 1
        if row["status"] == "running" or ReplyDispatcher.is_running(thread_id):
            running += 1
        snooze_until = state.get("snooze_until") if state else None
        if M._is_snoozed(snooze_until if isinstance(snooze_until, str) else None):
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


def _patch(monkeypatch, rows, overrides):
    monkeypatch.setattr(M, "_load_thread_flags", lambda enabled: rows)
    monkeypatch.setattr(M, "get_state_store", lambda: _FakeStore(overrides))


def _stats_dict(resp) -> dict:
    return resp.model_dump()


def _mixed_rows(n: int = 300) -> list:
    rows = []
    for i in range(n):
        rows.append(_row(
            f"hermes:t{i}",
            agent="hermes" if i % 3 else "agy",
            archived=(i % 11 == 0),
            unread=(i % 5 == 0),
            starred=(i % 7 == 0),
            status="running" if i % 97 == 0 else "idle",
        ))
    return rows


def _mixed_overrides(rows) -> dict:
    future = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 3600))
    past = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 3600))
    ids = [r["id"] for r in rows]
    return {
        # 状態行つき（上書きあり）
        ids[1]: {"archived": False, "unread": True, "pinned": True, "starred": False,
                 "snooze_until": future, "labels": ["work", "urgent"]},
        ids[2]: {"archived": True},
        ids[3]: {"archived": None, "unread": False, "pinned": False, "starred": True,
                 "snooze_until": past, "labels": ["work"]},
        ids[4]: {"unread": None, "pinned": None, "snooze_until": "not-a-date",
                 "labels": ["later", "work"]},
        # アーカイブ済み + ラベル（include_archived=False で落ちること）
        ids[5]: {"archived": True, "labels": ["archived-label"]},
        # 存在しないスレッドの状態行（数えないこと）
        "hermes:gone": {"archived": False, "unread": True, "pinned": True,
                        "labels": ["ghost"]},
    }


def test_stats_matches_reference_algorithm(monkeypatch):
    """/stats の数字が旧実装（全行 _effective_flag + is_running）と完全一致する。"""
    rows = _mixed_rows()
    overrides = _mixed_overrides(rows)
    _patch(monkeypatch, rows, overrides)

    got = _stats_dict(M.get_thread_stats(_auth=None))
    want = _reference_stats(rows, overrides)
    assert got == want
    assert got["total"] == len(rows)
    assert got["by_agent"] == {"hermes": 200, "agy": 100}


def test_stats_counts_running_from_active_procs(monkeypatch):
    """_active_procs に載っている（poll() が None の）スレッドが running に数えられる。"""
    rows = _mixed_rows(50)

    class _Proc:
        def poll(self):
            return None

    # t0 は archived（i % 11 == 0）なので running 以前にアーカイブで落ちる。
    # 上書きの無い・アーカイブでない行（t1）で判定する。
    with ReplyDispatcher._lock:
        ReplyDispatcher._active_procs["hermes:t1"] = _Proc()  # type: ignore[assignment]
    try:
        _patch(monkeypatch, rows, {})
        got = _stats_dict(M.get_thread_stats(_auth=None))
        # 参照実装も proc が生きているうちに計算する（is_running の結果が揃う）。
        want = _reference_stats(rows, {})
    finally:
        with ReplyDispatcher._lock:
            ReplyDispatcher._active_procs.pop("hermes:t1", None)
    assert got["running"] == 1
    assert got == want


def test_stats_does_not_call_is_running_per_thread(monkeypatch):
    """B134 の本体: /stats は 2763 行ぶん `is_running()` を呼ばない。

    状態行の無い 2000 行 + 状態行 5 行のデータで、呼び出し回数が
    「run を持ち得るスレッド数」以下であることを固定する。ここが全行ループに
    戻ると（旧実装）2000 回以上になる。
    """
    rows = [_row(f"hermes:p{i}", unread=(i % 2 == 0)) for i in range(2000)]
    rows += [_row(f"hermes:s{i}") for i in range(5)]
    overrides = {f"hermes:s{i}": {"pinned": True} for i in range(5)}

    calls = []
    real = ReplyDispatcher.is_running.__func__

    def _counting(cls, thread_id):
        calls.append(thread_id)
        return real(cls, thread_id)

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(_counting))
    _patch(monkeypatch, rows, overrides)

    got = _stats_dict(M.get_thread_stats(_auth=None))
    assert got["total"] == 2005
    assert len(calls) == 0, f"is_running called {len(calls)} times (expected 0)"
    assert got["pinned"] == 5
    assert got["unread"] == 1000


def test_stats_fast_path_only_skips_rows_without_state(monkeypatch):
    """状態行のあるスレッドでは従来どおり上書きが効く（速い経路に飲まれない）。"""
    rows = [_row("hermes:a", archived=False, unread=True, starred=True),
            _row("hermes:b", archived=True, unread=True, starred=True)]
    overrides = {"hermes:a": {"archived": True},
                 "hermes:b": {"archived": False, "unread": False}}
    _patch(monkeypatch, rows, overrides)
    got = _stats_dict(M.get_thread_stats(_auth=None))
    assert got == {"total": 2, "active": 1, "archived": 1, "unread": 0,
                   "pinned": 0, "starred": 1, "running": 0, "snoozed": 0,
                   "by_agent": {"hermes": 2}}


def test_labels_skips_threads_without_state(monkeypatch):
    """/labels は状態行の無いスレッドで `_effective_flag()` を呼ばない。

    ラベルは thread_states にしか無いので、状態行の無い 1000 行は数えるものが無い。
    ここを全行ループに戻すと呼び出し回数が 1000 回以上になる。
    """
    rows = [_row(f"hermes:p{i}") for i in range(1000)]
    rows += [_row(f"hermes:s{i}") for i in range(4)]
    overrides = {
        "hermes:s0": {"archived": False, "labels": ["work", "work"]},
        "hermes:s1": {"archived": False, "labels": ["work"]},
        "hermes:s2": {"archived": True, "labels": ["archived-only"]},
        "hermes:s3": {"archived": False, "labels": []},
        "hermes:gone": {"labels": ["ghost"]},
    }

    calls = []
    real = M._effective_flag

    def _counting(state, key, raw):
        calls.append(key)
        return real(state, key, raw)

    monkeypatch.setattr(M, "_effective_flag", _counting)
    _patch(monkeypatch, rows, overrides)

    resp = M.list_labels(include_archived=False, _auth=None)
    counts = {item.name: item.count for item in resp.labels}
    # - 状態行の無い 1000 行はスキップ（呼び出しは状態行 4 件ぶんだけ）
    assert len(calls) <= 4, f"_effective_flag called {len(calls)} times"
    assert counts == {"work": 3}  # s0 は ["work","work"] で2件、s1 で1件
    # abandoned: 存在しないスレッドの状態行は数えない
    assert "ghost" not in counts
    assert "archived-label" not in counts

    resp_all = M.list_labels(include_archived=True, _auth=None)
    counts_all = {item.name: item.count for item in resp_all.labels}
    assert counts_all == {"work": 3, "archived-only": 1}
