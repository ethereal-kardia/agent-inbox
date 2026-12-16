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
    fun listPickFocusesExistingElseUsesEmptyPane() {
        // 表示中のスレッドを触ったらそのペインへフォーカス
        assertEquals(0, paneSlotForListPick(listOf("a", "b"), activeSlot = 1, visibleCount = 2, threadId = "a"))
        // アクティブが空きならそこ
        assertEquals(1, paneSlotForListPick(listOf("a", ""), activeSlot = 1, visibleCount = 2, threadId = "c"))
        // アクティブが見ているセッションでも、空きペインがあればそちらに入れて潰さない
        assertEquals(1, paneSlotForListPick(listOf("a", ""), activeSlot = 0, visibleCount = 2, threadId = "c"))
        assertEquals(1, paneSlotForListPick(listOf("a", "", "b", ""), activeSlot = 0, visibleCount = 4, threadId = "c"))
        // 空きが無ければアクティブペインを切り替える
        assertEquals(1, paneSlotForListPick(listOf("a", "b"), activeSlot = 1, visibleCount = 2, threadId = "c"))
        assertEquals(0, paneSlotForListPick(listOf("a", "b"), activeSlot = 0, visibleCount = 2, threadId = "c"))
        // 画面外のスロットに入っているスレッドは visibleCount 内にいなければフォーカス扱いしない
        assertEquals(0, paneSlotForListPick(listOf("a", "b", "c"), activeSlot = 0, visibleCount = 2, threadId = "c"))
    }
}
