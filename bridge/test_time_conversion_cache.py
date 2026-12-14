"""B137: to_iso_utc / parse_epoch の値単位メモ化の回帰テスト。

`/threads?limit=150` は1リクエストで同じタイムスタンプを何百回も
ISO 文字列 <-> epoch に変換していた（実測 to_iso_utc 450回 / parse_epoch 1051回）。
値単位でメモ化しているので、
  - 同じ入力は下層の datetime 変換1回だけで済む（パース回数のカウント）
  - 出力は旧実装（参照実装）と完全一致する
を固定する。メモ化を外すと fromisoformat/fromtimestamp のカウントが増えて落ちる。
"""

from datetime import datetime, timezone

import agent_inbox_bridge.adapters as adapters
from agent_inbox_bridge.adapters import parse_epoch, to_iso_utc


class _SpyDateTime(datetime):
    calls = {"fromisoformat": 0, "fromtimestamp": 0}

    @classmethod
    def fromisoformat(cls, s):
        cls.calls["fromisoformat"] += 1
        return super().fromisoformat(s)

    @classmethod
    def fromtimestamp(cls, ts, tz=None):
        cls.calls["fromtimestamp"] += 1
        return super().fromtimestamp(ts, tz)


def _reference_to_iso_utc(val) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            return val
    return str(val)


def _reference_parse_epoch(val):
    if not val:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _clear_caches():
    to_iso_utc.cache_clear()
    parse_epoch.cache_clear()


def test_to_iso_utc_same_value_converts_once(monkeypatch):
    """同じ値の2回目以降は datetime 変換を再実行しない（キャッシュヒット）。"""
    _clear_caches()
    try:
        monkeypatch.setattr(adapters, "datetime", _SpyDateTime)
        _SpyDateTime.calls = {"fromisoformat": 0, "fromtimestamp": 0}

        for _ in range(3):
            assert to_iso_utc(1700000000.0) == "2023-11-14T22:13:20+00:00"
        assert _SpyDateTime.calls["fromtimestamp"] == 1

        iso = "2026-12-15T00:00:00Z"
        for _ in range(3):
            assert to_iso_utc(iso)
        assert _SpyDateTime.calls["fromisoformat"] == 1

        # 別の値は別途変換される
        to_iso_utc(1700000001.0)
        assert _SpyDateTime.calls["fromtimestamp"] == 2

        # 認証などの別呼び出しと競合しないよう、内部 dict が新しい dict を返さないことを確認
        first = to_iso_utc(1700000000.0)
        second = to_iso_utc(1700000000.0)
        assert first == second and first == "2023-11-14T22:13:20+00:00"
    finally:
        _clear_caches()


def test_parse_epoch_same_string_parses_once(monkeypatch):
    """同じ ISO 文字列の再パースは1回だけ（一覧の並び替えでの再パースを潰す）。"""
    _clear_caches()
    try:
        monkeypatch.setattr(adapters, "datetime", _SpyDateTime)
        _SpyDateTime.calls = {"fromisoformat": 0, "fromtimestamp": 0}

        iso = "2026-12-15T00:00:00.123456+00:00"
        values = [parse_epoch(iso) for _ in range(5)]
        assert len(set(values)) == 1
        assert values[0] == _reference_parse_epoch(iso)
        assert _SpyDateTime.calls["fromisoformat"] == 1

        other = "2026-12-15T01:02:03Z"
        assert parse_epoch(other) == _reference_parse_epoch(other)
        assert _SpyDateTime.calls["fromisoformat"] == 2

        assert parse_epoch("") == 0.0
        assert parse_epoch(None) == 0.0
    finally:
        _clear_caches()


def test_outputs_match_reference_implementation():
    """変換結果は旧実装と完全一致（意味を変えない）。"""
    _clear_caches()
    try:
        iso_inputs = [
            None,
            "",
            0,
            1700000000,
            1700000000.123456,
            "2026-12-15T00:00:00Z",
            "2026-12-15T09:00:00+09:00",
            "2026-12-15T00:00:00",
            "not-a-timestamp",
        ]
        for val in iso_inputs:
            assert to_iso_utc(val) == _reference_to_iso_utc(val), val

        epoch_inputs = [
            None,
            "",
            "2026-12-15T00:00:00Z",
            "2026-12-15T09:00:00+09:00",
            "2026-12-15T00:00:00",
            "2026-12-15T00:00:00.123456+00:00",
            "not-a-timestamp",
        ]
        for val in epoch_inputs:
            assert parse_epoch(val) == _reference_parse_epoch(val), val
    finally:
        _clear_caches()


def test_caches_are_bounded():
    """無制限キャッシュにしない（DB 由来の値が増え続けてもメモリが青天井にならない）。"""
    assert to_iso_utc.cache_parameters()["maxsize"] is not None
    assert parse_epoch.cache_parameters()["maxsize"] is not None
    assert to_iso_utc.cache_parameters()["maxsize"] <= 16384
    assert parse_epoch.cache_parameters()["maxsize"] <= 16384
