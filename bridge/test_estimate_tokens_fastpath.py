"""B136: estimate_tokens の C 実装化（文字ループ撤去）の回帰テスト。"""

import builtins

from agent_inbox_bridge.context_usage import estimate_tokens


def _reference(text):
    if not text:
        return 0
    ascii_chars = 0
    wide_chars = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_chars += 1
        else:
            wide_chars += 1
    return (ascii_chars + 3) // 4 + wide_chars


def test_estimate_tokens_matches_reference_on_mixed_text():
    samples = [
        None,
        "",
        "a",
        "abcd",
        "abcde",
        "hello world\n\tcode: x = 1",
        "日本語のテキストです",
        "hello 世界 mixed 123 日本語",
        "emoji 😀🚀 and ascii",
        "\u007f" * 5 + "\u0080" * 2,
        "ASCII" * 1000 + "日本語" * 500,
    ]
    for text in samples:
        assert estimate_tokens(text) == _reference(text), repr(text)


def test_estimate_tokens_does_not_loop_per_character(monkeypatch):
    def _raise(*_args, **_kwargs):
        raise AssertionError("per-character ord() loop is back in estimate_tokens")

    text = "abc 日本語 " * 5000
    expected = _reference(text)
    monkeypatch.setattr(builtins, "ord", _raise)
    assert estimate_tokens(text) == expected
    assert estimate_tokens("ascii only " * 1000) == (11000 + 3) // 4
