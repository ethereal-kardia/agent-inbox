package com.agentinbox.app.ui

import com.agentinbox.app.data.ReplyShortcut
import org.junit.Assert.assertEquals
import org.junit.Test

class ShortcutGridLayoutTest {

    @Test
    fun clampShortcutMaxRows_clampsBetweenOneAndTen() {
        assertEquals(1, clampShortcutMaxRows(-5))
        assertEquals(1, clampShortcutMaxRows(0))
        assertEquals(1, clampShortcutMaxRows(1))
        assertEquals(5, clampShortcutMaxRows(5))
        assertEquals(10, clampShortcutMaxRows(10))
        assertEquals(10, clampShortcutMaxRows(99))
    }

    @Test
    fun clampShortcutColumns_clampsBetweenTwoAndEight() {
        assertEquals(2, clampShortcutColumns(0))
        assertEquals(2, clampShortcutColumns(2))
        assertEquals(6, clampShortcutColumns(6))
        assertEquals(8, clampShortcutColumns(8))
        assertEquals(8, clampShortcutColumns(20))
    }

    @Test
    fun shortcutGridRowCount_computesRowsForShortcuts() {
        assertEquals(1, shortcutGridRowCount(0, 6))
        assertEquals(1, shortcutGridRowCount(6, 6))
        assertEquals(2, shortcutGridRowCount(7, 6))
        assertEquals(5, shortcutGridRowCount(30, 6))
        assertEquals(10, shortcutGridRowCount(60, 6))
    }

    @Test
    fun shortcutGridTotalRows_expandsToTargetRowsWithEmptySlots() {
        assertEquals(2, shortcutGridTotalRows(shortcutCount = 6, columns = 6, targetRows = 2))
        assertEquals(5, shortcutGridTotalRows(shortcutCount = 6, columns = 6, targetRows = 5))
        assertEquals(10, shortcutGridTotalRows(shortcutCount = 0, columns = 6, targetRows = 10))
        assertEquals(4, shortcutGridTotalRows(shortcutCount = 20, columns = 6, targetRows = 2))
    }

    @Test
    fun shortcutGridMaxHeightDp_matchesCompactDimensions() {
        // 26dp button + 3dp spacing
        assertEquals(26, shortcutGridMaxHeightDp(1))
        assertEquals(142, shortcutGridMaxHeightDp(5))
        assertEquals(287, shortcutGridMaxHeightDp(10))
        assertEquals(287, shortcutGridMaxHeightDp(20))
    }

    @Test
    fun moveShortcut_reordersItemAndIgnoresOutOfBounds() {
        val items = listOf("a", "b", "c").map { ReplyShortcut(id = it, label = it, text = it) }
        assertEquals(listOf("b", "a", "c"), moveShortcut(items, 0, 1).map { it.id })
        assertEquals(listOf("a", "c", "b"), moveShortcut(items, 2, 1).map { it.id })
        assertEquals(listOf("a", "b", "c"), moveShortcut(items, -1, 1).map { it.id })
        assertEquals(listOf("a", "b", "c"), moveShortcut(items, 0, 9).map { it.id })
    }

    @Test
    fun moveShortcutRow_swapsRowsWithTailPreserved() {
        val items = listOf("1", "2", "3", "4", "5").map { ReplyShortcut(id = it, label = it, text = it) }
        // columns=3 -> row0=[1,2,3], row1=[4,5]
        assertEquals(listOf("4", "5", "1", "2", "3"), moveShortcutRow(items, 3, 1, 0).map { it.id })
        assertEquals(listOf("4", "5", "1", "2", "3"), moveShortcutRow(items, 3, 0, 1).map { it.id })
        assertEquals(listOf("1", "2", "3", "4", "5"), moveShortcutRow(items, 3, 0, 5).map { it.id })
    }

    @Test
    fun insertShortcutInRow_insertsAtEndOfTargetRow() {
        val items = listOf("1", "2", "3", "4").map { ReplyShortcut(id = it, label = it, text = it) }
        val extra = ReplyShortcut(id = "x", label = "x", text = "x")
        // columns=2 -> row0=[1,2], row1=[3,4]
        assertEquals(listOf("1", "2", "x", "3", "4"), insertShortcutInRow(items, 2, 0, extra).map { it.id })
        assertEquals(listOf("1", "2", "3", "4", "x"), insertShortcutInRow(items, 2, 1, extra).map { it.id })
        assertEquals(listOf("1", "2", "3", "4", "x"), insertShortcutInRow(items, 2, 9, extra).map { it.id })
    }

    @Test
    fun composerRowHeightHelpers_clampAndScaleCompactly() {
        assertEquals(16, clampComposerRowHeightDp(10))
        assertEquals(18, clampComposerRowHeightDp(18))
        assertEquals(36, clampComposerRowHeightDp(50))

        assertEquals(9, composerLabelFontSizeSp(16))
        assertEquals(10, composerLabelFontSizeSp(20))
        assertEquals(11, composerLabelFontSizeSp(26))
        assertEquals(12, composerLabelFontSizeSp(34))

        assertEquals(12, composerIconSizeDp(16))
        assertEquals(14, composerIconSizeDp(20))
        assertEquals(20, composerIconSizeDp(26))
        assertEquals(20, composerIconSizeDp(34))

        // 18dp height -> 2dp spacing: 5 rows = 98dp, 10 rows = 198dp
        assertEquals(98, shortcutGridMaxHeightDp(5, 18))
        assertEquals(198, shortcutGridMaxHeightDp(10, 18))
    }
}