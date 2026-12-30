package com.agentinbox.app.ui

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
    fun shortcutGridMaxHeightDp_matchesCompactDimensions() {
        // 26dp button + 3dp spacing
        assertEquals(26, shortcutGridMaxHeightDp(1))
        assertEquals(142, shortcutGridMaxHeightDp(5))
        assertEquals(287, shortcutGridMaxHeightDp(10))
        assertEquals(287, shortcutGridMaxHeightDp(20))
    }
}