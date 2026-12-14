"""cycle 99 / B146: スニペット生成の空白畳み込みを re.sub から split/join に変えた契約。

`extract_snippet()` は検索で返すページ150件ぶん、本文ヒット（1件あたり数万文字）を
丸ごと空白畳み込み＋NFKC していた。実DBコピー実測（?q=git）では E2E 36.7ms のうち
スニペット組み立てが 17.2ms で、内訳の大半が `re.sub(r"\\s+", " ", text)`（12.5ms）。
`" ".join(text.split())` は \s と同じ空白集合（全 Unicode コードポイントで一致）を
C 実装で畳むだけなので出力は 1 バイトも変わらない（12.5ms → 3.2ms）。

このファイルで固定する不変条件:
  1. 出力は旧実装（re.sub + strip）と完全一致（全角・NBSP・行区切り・制御空白・
     サロゲート外の各種空白、複数語・マッチ無し・長文の省略記号）
  2. extract_snippet は re.sub を呼ばない（高速経路が壊れたら落ちる）
"""

from agent_inbox_bridge import search_index as si


def _legacy_extract_snippet(text, terms, radius_before=30, radius_after=55):
    import re

    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return ""
    norm_cleaned = si.normalize_text(cleaned)
    idx = -1
    matched_term = ""
    for term in terms:
        pos = norm_cleaned.find(term)
        if pos != -1 and (idx == -1 or pos < idx):
            idx = pos
            matched_term = term
    if idx == -1:
        if len(cleaned) <= radius_before + radius_after:
            return cleaned
        return f"{cleaned[:radius_before + radius_after]}…"
    start = max(0, idx - radius_before)
    end = min(len(cleaned), idx + len(matched_term) + radius_after)
    snippet = cleaned[start:end]
    if start > 0:
        snippet = f"…{snippet}"
    if end < len(cleaned):
        snippet = f"{snippet}…"
    return snippet


def test_snippet_whitespace_collapse_matches_legacy_re_sub():
    cases = [
        "",
        "   \t\n\r  ",
        "plain needle text",
        "  先頭と末尾に空白  \n\n  needle\t\tが ある  ",
        "改行\r\n改行\n改行です\u00a0needle\u2028区切り\u2029段落\x1c制御\x1f空白",
        "全角　スペース　　と needle",
        "ＡＢＣ　needle　ＸＹＺ",
        "a" * 300 + " need" + "le " + "b" * 300,
        "No match here, only padding " * 20,
        "マッチしない長文 " * 100,
        "needle",
    ]
    for text in cases:
        for terms in (["needle"], ["nomatch"], ["needle", "マッチ"], []):
            expected = _legacy_extract_snippet(text, terms)
            got = si.extract_snippet(text, terms)
            assert got == expected, (text[:60], terms)


def test_snippet_uses_whitespace_fastpath_without_invoking_re_sub(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("extract_snippet must not call re.sub for whitespace")

    # si.re は標準 re モジュール。テスト内だけ差し替え、終了時に monkeypatch が戻す。
    monkeypatch.setattr(si.re, "sub", boom)

    text = "前半 " * 1000 + "\n\t  needle が ある  " + "後半 " * 1000
    snippet = si.extract_snippet(text, ["needle"])
    assert "needle" in snippet
    assert "\n" not in snippet and "\t" not in snippet
    assert snippet.startswith("…") and snippet.endswith("…")
