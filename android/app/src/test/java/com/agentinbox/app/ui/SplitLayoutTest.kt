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

    @Test
    fun resolveNewSessionSlotKeepsReservedEvenIfActiveMoved() {
        // 予約スロット(1)が空のままなら、待ち中に activeSlot が 0 へ移っても予約スロットへ入る
        assertEquals(
            1,
            resolveNewSessionSplitSlot(
                slots = listOf("a", ""),
                reservedSlot = 1,
                activeSlot = 0,
                visibleCount = 2,
                threadId = "new-1"
            )
        )
        // 待ち中に予約スロット(1)が別スレッドで埋まったら、他の空きスロット(2)へ入れる
        assertEquals(
            2,
            resolveNewSessionSplitSlot(
                slots = listOf("a", "b", "", ""),
                reservedSlot = 1,
                activeSlot = 0,
                visibleCount = 4,
                threadId = "new-2"
            )
        )
        // 予約スロットも他スロットも全部埋まっていれば予約スロット(1)へ入れる
        assertEquals(
            1,
            resolveNewSessionSplitSlot(
                slots = listOf("a", "b"),
                reservedSlot = 1,
                activeSlot = 0,
                visibleCount = 2,
                threadId = "new-3"
            )
        )
        // 既に表示中のスレッドならそのスロットを返す
        assertEquals(
            0,
            resolveNewSessionSplitSlot(
                slots = listOf("new-4", ""),
                reservedSlot = 1,
                activeSlot = 1,
                visibleCount = 2,
                threadId = "new-4"
            )
        )
        // reservedSlot が null なら paneSlotForListPick と同じ規則
        assertEquals(
            1,
            resolveNewSessionSplitSlot(
                slots = listOf("a", ""),
                reservedSlot = null,
                activeSlot = 0,
                visibleCount = 2,
                threadId = "new-5"
            )
        )
    }
}
