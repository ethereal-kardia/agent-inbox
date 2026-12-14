"""cycle 104 / B151: 検索一覧 (`?q=`) のメタ正規化・スニペット抽出キャッシュの契約。

実DBコピー実測 (2782スレッド・in-process p50, 同一データ):
  `list_threads(q="the")` 12.0ms → 9.1ms (1.32x)。
  うち search_thread_matches のメタ正規化 2.1ms → 0.59ms、
  apply_body_snippets (150件) 1.9ms → 0.33ms。
アプリは同じ q を20秒毎に取り直すため、合成済みメタ文字列と抽出済みスニペットを
入力キー付きで使い回す（両方とも純関数なので値は常に同じ）。

このファイルで固定する不変条件:
  1. 2回目の検索ではメタ正規化の normalize_text が呼ばれない（キャッシュヒット）
  2. フィールドが変わったスレッドは別キーとして再計算される（古い値を返さない）
  3. スニペットは2回目以降 normalize_text を呼ばず、参照実装と完全一致する
  4. 語・半径が違えば別エントリ。予算を超える巨大本文はキャッシュしない
  5. キャッシュを捨てても結果は変わらない・並行呼び出しでも値が壊れない
"""

import threading

import pytest

from agent_inbox_bridge import search_index as si
from agent_inbox_bridge.models import ThreadSummary


@pytest.fixture(autouse=True)
def _clear_presentation_caches():
    si.clear_normalize_cache()
    si.clear_search_presentation_cache()
    yield
    si.clear_normalize_cache()
    si.clear_search_presentation_cache()


def _thread(i: int, **over) -> ThreadSummary:
    data = dict(
        id=f"hermes:t{i}",
        agent="hermes",
        external_id=f"t{i}",
        title=f"スレッド {i}",
        snippet=f"既定のスニペット {i}",
        status="idle",
        workspace="/home/kirin/workspace/agent-inbox",
        updated_at="2026-12-15T00:00:00Z",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=2,
    )
    data.update(over)
    return ThreadSummary(**data)


def _count_normalize(monkeypatch):
    calls = []
    real = si.normalize_text

    def spy(text):
        calls.append(text)
        return real(text)

    monkeypatch.setattr(si, "normalize_text", spy)
    return calls


def test_meta_normalization_is_reused_across_searches(monkeypatch):
    threads = [_thread(i, title=f"alpha スレッド {i}") for i in range(3)]
    calls = _count_normalize(monkeypatch)

    first = si.search_thread_matches(threads, "alpha", set())
    first_calls = len(calls)
    # 初回: クエリ語の正規化1回 + スレッド3件ぶん
    assert first_calls == 4
    assert first.matched_ids == {f"hermes:t{i}" for i in range(3)}

    second = si.search_thread_matches(threads, "alpha", set())
    # 2回目: クエリ語のみ。メタ正規化はキャッシュヒットで normalize_text に触れない
    assert len(calls) - first_calls == 1
    assert second.matched_ids == first.matched_ids


def test_meta_cache_reflects_changed_thread_fields():
    base = _thread(1, title="alpha スレッド")
    assert si.search_thread_matches([base], "alpha", set()).matched_ids == {"hermes:t1"}

    changed = base.model_copy(update={"title": "beta スレッド", "note": "gamma"})
    assert si.search_thread_matches([changed], "alpha", set()).matched_ids == set()
    assert si.search_thread_matches([changed], "gamma", set()).matched_ids == {"hermes:t1"}
    # ラベルの追加もキーに含まれる
    labeled = base.model_copy(update={"labels": ["delta"]})
    assert si.search_thread_matches([labeled], "delta", set()).matched_ids == {"hermes:t1"}


def test_extract_snippet_is_reused_and_matches_reference(monkeypatch):
    text = "前置き " * 40 + "ここに NEEDLE がある " + "後置き " * 40
    terms = ["needle"]
    reference = si._extract_snippet_uncached(text, terms)
    calls = _count_normalize(monkeypatch)

    first = si.extract_snippet(text, terms)
    assert len(calls) == 1  # 空白畳み込み後の本文を正規化
    assert first == reference

    second = si.extract_snippet(text, terms)
    assert second == reference
    assert len(calls) == 1  # 2回目は normalize_text を呼ばない


def test_snippet_cache_distinguishes_terms_and_radii():
    text = "alpha " + "x" * 80 + " beta " + "y" * 80
    a1 = si.extract_snippet(text, ["alpha"])
    b1 = si.extract_snippet(text, ["beta"])
    assert a1 != b1
    assert si.extract_snippet(text, ["alpha"], radius_before=5, radius_after=5) != a1


def test_oversized_snippet_text_is_not_cached(monkeypatch):
    monkeypatch.setattr(si, "_SNIPPET_CACHE_MAX_CHARS", 10)
    text = "needle " + "z" * 100
    calls = _count_normalize(monkeypatch)
    si.extract_snippet(text, ["needle"])
    si.extract_snippet(text, ["needle"])
    assert len(calls) == 2
    assert si._SNIPPET_CACHE == {}


def test_presentation_cache_clear_keeps_results(monkeypatch):
    threads = [_thread(i, title=f"omega {i}") for i in range(2)]
    body = {t.id: f"本文 omega {i}" for i, t in enumerate(threads)}
    matches = si.ThreadSearchMatches(["omega"], set(body), body)
    first = [t.snippet for t in si.apply_body_snippets(threads, matches)]

    calls = _count_normalize(monkeypatch)
    second = [t.snippet for t in si.apply_body_snippets(threads, matches)]
    assert second == first
    assert calls == []  # スニペットはキャッシュから

    si.clear_search_presentation_cache()
    third = [t.snippet for t in si.apply_body_snippets(threads, matches)]
    assert third == first


def test_presentation_caches_are_bounded(monkeypatch):
    monkeypatch.setattr(si, "_META_NORM_CACHE_MAX_ENTRIES", 2)
    threads = [_thread(i, title=f"bound {i}") for i in range(5)]
    for t in threads:
        si.normalized_thread_meta(t)
    assert len(si._META_NORM_CACHE) <= 2

    monkeypatch.setattr(si, "_SNIPPET_CACHE_MAX_ENTRIES", 2)
    for i in range(5):
        si.extract_snippet(f"bound needle {i}", ["needle"])
    assert len(si._SNIPPET_CACHE) <= 2


def test_presentation_caches_are_thread_safe():
    threads = [_thread(i, title=f"並行 alpha {i}") for i in range(40)]
    errors = []
    results = []

    def worker():
        try:
            values = [si.normalized_thread_meta(t) for t in threads]
            snips = [si.extract_snippet(f"並行 alpha body {i} " * 3, ["alpha"]) for i in range(10)]
            results.append((values, snips))
        except Exception as exc:  # pragma: no cover - 失敗時のみ
            errors.append(exc)

    pool = [threading.Thread(target=worker) for _ in range(8)]
    for th in pool:
        th.start()
    for th in pool:
        th.join()

    assert errors == []
    ref_values = [si.normalized_thread_meta(t) for t in threads]
    for values, _ in results:
        assert values == ref_values
