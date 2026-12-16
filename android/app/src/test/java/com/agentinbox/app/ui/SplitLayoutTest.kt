package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class SplitLayoutTest {
    @Test
    fun portraitAndLandscapeHaveIndependentSettings() {
        assertEquals(
            SplitGridSpec(1, 2),
            splitGridForOrientation(1, 2, 2, 1, isLandscape = false)
        )
        assertEquals(
            SplitGridSpec(2, 1),
            splitGridForOrientation(1, 2, 2, 1, isLandscape = true)
        )
    }

    @Test
    fun fullRangeIsAllowedRegardlessOfScreenSize() {
        // 1x1〜4x4 は向きに関係なく設定どおり（画面サイズで縮めない）
        assertEquals(
            SplitGridSpec(4, 4),
            splitGridForOrientation(4, 4, 4, 4, isLandscape = false)
        )
        assertEquals(
            SplitGridSpec(4, 4),
            splitGridForOrientation(4, 4, 4, 4, isLandscape = true)
        )
    }

    @Test
    fun valuesAreClampedToSupportedRange() {
        assertEquals(
            SplitGridSpec(4, 4),
            splitGridForOrientation(9, 9, 0, 0, isLandscape = false)
        )
        assertEquals(
            SplitGridSpec(1, 1),
            splitGridForOrientation(9, 9, 0, 0, isLandscape = true)
        )
    }

    @Test
    fun choosePaneSlotUsesActiveSlotThenFirstEmpty() {
        assertEquals(1, choosePaneSlotForThread(listOf("a", ""), 1, 2, "b"))
        // active スロットが空ならそこを使う（仕様: active スロット -> 先頭の空き）
        assertEquals(1, choosePaneSlotForThread(listOf("", ""), 1, 2, "b"))
        assertEquals(0, choosePaneSlotForThread(listOf("a", "b"), 1, 2, "a"))
    }
}
