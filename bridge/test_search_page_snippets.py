"""cycle 81 / B129: 検索（`?q=`）のホットパスを速くした契約を固定する。

背景（実DBコピー 2759スレッド・ライブ :8765 実HTTP p50/12サンプル）:
  `GET /api/v1/threads?q=the&limit=150&include_archived=true` は **489ms** だった
  （フィルタ無しの一覧は B128 後 10.9ms なので、検索だけが 45 倍遅い）。
  cProfile の内訳（1リクエスト）:
    - snippet 抽出 1263 件（返すのは150件だけ）… 110ms
    - normalize_text 25,359 回 … 182ms（メッセージ本文 2MB の NFKC が 85ms）
    - opencode の `part` LIKE 走査＋json パース … 122ms
    - `_load_raw_threads`（全件列挙）… 95ms

このファイルで固定する不変条件:
  1. snippet（本文の抜粋）は「実際に返すページ」の件数ぶんしか組み立てない
     （ヒット全件ぶん抽出する実装に戻ると落ちる）
  2. ページ分だけにしても items/total/並び順/snippet は従来と完全一致（バイト一致）
  3. normalize_text は同じ入力に対して NFKC を1回しか回さない（メモ化）
  4. メモ化しても結果は素の NFKC+lower と同値で、文字数予算を超えたらキャッシュしない
"""

import json
import unicodedata

import pytest

import agent_inbox_bridge.main as M
from agent_inbox_bridge import search_index as si
from agent_inbox_bridge.models import ThreadSummary

from test_bridge import client  # noqa: F401  (conftest の隔離DBを有効にする)


def _thread(i: int, updated_offset: float = 0.0) -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:t{i}",
        agent="hermes",
        external_id=f"t{i}",
        title=f"スレッド {i}",
        snippet=f"既定のスニペット {i}",
        status="idle",
        workspace="/home/kirin/workspace/agent-inbox",
        updated_at="2026-12-14T%02d:%02d:00Z" % (10 + (i // 60) % 12, i % 60),
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=2,
    )


def _kw(**over):
    params = dict(
        agent=None, status=None, q=None, workspace=None, label=None,
        unread_only=False, pinned_only=False, starred_only=False, running_only=False,
        has_note=False, include_archived=True, snoozed_only=False, include_snoozed=True,
        limit=150, offset=0, _auth=None,
    )
    params.update(over)
    return params


@pytest.fixture
def forty_matches(monkeypatch):
    """40件が本文ヒットする状態を作る（`?q=needle` 相当）。"""
    threads = [_thread(i) for i in range(40)]
    body = {f"hermes:t{i}": f"本文には needle が入っている {i}" for i in range(40)}
    monkeypatch.setattr(M, "get_enabled_agents", lambda: ["hermes"])
    monkeypatch.setattr(M, "_load_raw_threads", lambda enabled: list(threads))
    monkeypatch.setattr(si, "search_hermes_term", lambda term, db_path=None: dict(body))
    monkeypatch.setattr(si, "get_agy_search_index", lambda: None)
    si.clear_normalize_cache()
    return threads, body


def test_snippets_are_built_only_for_the_returned_page(forty_matches, monkeypatch):
    """ヒット全件（40件）ぶん snippet を組み立てる実装に戻ったら落ちる。"""
    calls = []
    real = si.extract_snippet

    def spy(text, terms, **kwargs):
        calls.append(text)
        return real(text, terms, **kwargs)

    monkeypatch.setattr(si, "extract_snippet", spy)

    res = M.list_threads(**_kw(q="needle", limit=5))

    assert res.total == 40
    assert len(res.items) == 5
    # ページの5件ぶんだけ（40件ぶん抽出していたら fail）
    assert len(calls) == 5
    for item in res.items:
        assert "needle" in item.snippet
        assert item.snippet != f"既定のスニペット {item.id.split('t')[-1]}"


def test_page_snippets_match_the_legacy_full_extraction(forty_matches):
    """ページ分だけにしても応答は従来（全件抽出）とバイト一致する。"""
    for limit, offset in ((5, 0), (7, 3), (150, 0), (5, 38)):
        new = M.list_threads(**_kw(q="needle", limit=limit, offset=offset))

        # 従来実装（search_threads がヒット全件ぶん snippet を作る）をそのまま再現
        store = M.get_state_store()
        overrides = store.get_all_thread_states()
        legacy = [M.apply_state_override(t, overrides.get(t.id)) for t in forty_matches[0]]
        legacy = si.search_threads(legacy, "needle", {"hermes"})
        legacy.sort(key=lambda t: (1 if t.pinned else 0, M.parse_epoch(t.updated_at)), reverse=True)
        legacy_response = M.ThreadListResponse(
            items=legacy[offset:offset + limit], total=len(legacy), limit=limit, offset=offset
        )

        assert json.loads(new.model_dump_json()) == json.loads(legacy_response.model_dump_json())


def test_normalize_text_is_memoized(monkeypatch):
    """同じ文字列で NFKC を毎回回す実装に戻ったら落ちる。"""
    si.clear_normalize_cache()
    calls = []
    real = unicodedata.normalize

    def spy(form, text):
        calls.append(text)
        return real(form, text)

    monkeypatch.setattr(si.unicodedata, "normalize", spy)

    text = "Ｈｅｌｌｏ　World リリース"
    assert si.normalize_text(text) == "hello world リリース"
    assert si.normalize_text(text) == "hello world リリース"
    assert si.normalize_text(text) == "hello world リリース"
    assert calls == [text]  # 1回だけ

    si.normalize_text("別の文字列")
    assert len(calls) == 2

    si.clear_normalize_cache()
    si.normalize_text(text)
    assert len(calls) == 3


def test_normalize_text_matches_plain_nfkc_for_tricky_inputs():
    """メモ化しても素の NFKC+lower と同値（全角・合成文字・結合文字）。"""
    cases = [
        "",
        "Hello World",
        "Ｈｅｌｌｏ　Ｗｏｒｌｄ",
        "①②③ ﬁle ㎞",
        "リリース Flexible",
        "e\u0301clair",  # e + combining acute
        "İstanbul",
        "ﾊﾝｶｸ ｶﾀｶﾅ",
        "mixed ＴＥＸＴ and 日本語",
        None,
    ]
    for text in cases:
        expected = unicodedata.normalize("NFKC", text or "").lower()
        assert si.normalize_text(text) == expected
        assert si.normalize_text(text) == expected  # 2回目（キャッシュ経由）も同値


def test_normalize_cache_respects_the_char_budget(monkeypatch):
    """予算超過時はキャッシュせず毎回計算する（結果は変わらない）。"""
    si.clear_normalize_cache()
    monkeypatch.setattr(si, "_NORM_CACHE_MAX_CHARS", 10)
    big = "ｘ" * 100
    assert si.normalize_text(big) == "x" * 100
    assert big not in si._NORM_CACHE  # 予算超えはキャッシュしない
    assert si._NORM_CACHE_CHARS == 0
    small = "ＡＢ"
    assert si.normalize_text(small) == "ab"
    assert small in si._NORM_CACHE
    si.clear_normalize_cache()
