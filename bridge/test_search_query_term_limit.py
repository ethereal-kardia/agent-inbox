"""cycle 160 / B207: `q=` の検索語数上限と空交差の打ち切り。

実DBコピー in-process 実測（ヒットキャッシュクリア後、2文字日本語語の q=）:
  8語 481ms / 20語 1108ms / 40語 3392ms / 60語 4615ms（URL は179文字）。
語ごとに本文検索（hermes の2文字語 LIKE 全走査 ~40ms 等）を回すため、語数が
無制限だと1リクエストが秒単位で FastAPI のスレッドプールを占有し、N1通知
(/runs)・N2キュー (/queue) の応答まで遅れる。

このファイルで固定する不変条件:
  1. parse_query_terms は MAX_QUERY_TERMS(8) 語で打ち切る（順序・重複除去は従来どおり）
  2. 9語目以降は本文検索を呼ばない
  3. AND 検索の交差が空になったら、残りの語は本文検索を呼ばずに打ち切る
  4. 8語以内のクエリの結果は従来と変わらない（交差・best_body_hit）
"""

from agent_inbox_bridge import search_index as si
from agent_inbox_bridge.models import ThreadSummary


def _thread(tid: str) -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid,
        title=f"title {tid}",
        snippet="",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-16T00:00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _stub_body(monkeypatch, hits_by_term):
    """`_search_body_hits` を差し替え、呼ばれた語を記録する。"""
    calls = []

    def fake(term, enabled_agents, agy_index, sync_agy=False):
        calls.append(term)
        return dict(hits_by_term.get(term, {}))

    monkeypatch.setattr(si, "_search_body_hits", fake)
    return calls


def test_parse_query_terms_caps_at_max():
    words = [f"w{i}x" for i in range(12)]
    terms = si.parse_query_terms(" ".join(words))
    assert len(terms) == si.MAX_QUERY_TERMS == 8
    assert terms == words[:8]


def test_parse_query_terms_dedupes_before_cap():
    q = "alpha alpha beta gamma delta epsilon zeta eta theta iota kappa"
    terms = si.parse_query_terms(q)
    assert len(terms) == 8
    assert terms[0] == "alpha"
    assert len(set(terms)) == len(terms)


def test_terms_beyond_cap_do_not_hit_body_search(monkeypatch):
    threads = [_thread("t1")]
    words = [f"term{i}" for i in range(12)]
    calls = _stub_body(monkeypatch, {w: {"t1": f"body {w}"} for w in words})
    norm = {"t1": ""}

    matches = si.search_thread_matches(
        threads, " ".join(words), set(), meta_norm=norm
    )

    assert calls == words[:8]
    assert matches.terms == words[:8]
    assert matches.matched_ids == {"t1"}


def test_empty_intersection_short_circuits_remaining_terms(monkeypatch):
    threads = [_thread("t1"), _thread("t2")]
    calls = _stub_body(
        monkeypatch,
        {
            "alpha": {"t1": "body alpha"},
            "missing": {},
            "beta": {"t1": "body alpha beta", "t2": "body beta"},
        },
    )
    norm = {"t1": "", "t2": ""}

    matches = si.search_thread_matches(
        threads, "alpha missing beta", set(), meta_norm=norm
    )

    # 交差が空になった後の "beta" は本文検索しない
    assert calls == ["alpha", "missing"]
    assert matches.matched_ids == set()
    # 途中までのヒットは保持される（snippet 用）
    assert set(matches.best_body_hit) == {"t1"}


def test_short_query_results_unchanged(monkeypatch):
    threads = [_thread("t1"), _thread("t2"), _thread("t3")]
    calls = _stub_body(
        monkeypatch,
        {
            "alpha": {"t1": "a alpha", "t2": "b alpha"},
            "beta": {"t2": "b alpha beta", "t3": "c beta"},
        },
    )
    norm = {"t1": "", "t2": "", "t3": ""}

    matches = si.search_thread_matches(
        threads, "alpha beta", set(), meta_norm=norm
    )

    assert calls == ["alpha", "beta"]
    assert matches.matched_ids == {"t2"}
    assert matches.best_body_hit == {"t1": "a alpha", "t2": "b alpha beta", "t3": "c beta"}
