"""B204: 解釈できない exec_policy 値を argv 解決でも fail-closed(readonly) にする。

B191 は保存値の解釈（state_store._normalize_exec_policy）だけを fail-closed にしたが、
実 argv を作る adapters.normalize_exec_policy / resolve_exec_flags は未知値を既定の
yolo に丸めたままだった（実測: resolve_exec_flags("hermes", "read_only") →
("yolo", "", ["--yolo"])＝全権限）。同じ名前の正規化が2つあり意味が逆、という穴を塞ぐ。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from agent_inbox_bridge.adapters import normalize_exec_policy, resolve_exec_flags  # noqa: E402
from agent_inbox_bridge.state_store import _normalize_exec_policy  # noqa: E402


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, "yolo"),
        ("", "yolo"),
        ("   ", "yolo"),
        ("yolo", "yolo"),
        (" YOLO ", "yolo"),
        ("standard", "standard"),
        ("readonly", "readonly"),
        # 解釈できない値は最小権限へ（既定 yolo に丸めない）
        ("read_only", "readonly"),
        ("godmode", "readonly"),
        ("sandbox", "readonly"),
        (1, "readonly"),
    ],
)
def test_normalize_exec_policy_matches_state_store(value, expected):
    assert normalize_exec_policy(value) == expected, value
    # state_store 側（B191）と同じ意味であること
    assert _normalize_exec_policy(value) == expected, value


@pytest.mark.parametrize("agent", ["hermes", "agy", "opencode"])
def test_resolve_exec_flags_unknown_policy_is_readonly(agent):
    for bad in ("read_only", "godmode", "sandbox"):
        effective, _note, flags = resolve_exec_flags(agent, bad)
        assert effective == "readonly", (agent, bad)
        assert "--yolo" not in flags, (agent, bad)
        assert "--dangerously-skip-permissions" not in flags, (agent, bad)
        assert "--auto" not in flags, (agent, bad)


def test_resolve_exec_flags_unspecified_still_yolo():
    assert resolve_exec_flags("hermes", None) == ("yolo", "", ["--yolo"])
    assert resolve_exec_flags("hermes", "") == ("yolo", "", ["--yolo"])
    assert resolve_exec_flags("agy", None) == ("yolo", "", ["--dangerously-skip-permissions"])
    assert resolve_exec_flags("opencode", None) == ("yolo", "", ["--auto"])


def test_resolve_exec_flags_unknown_agent_is_unchanged():
    assert resolve_exec_flags("mystery", "read_only") == ("yolo", "", [])
