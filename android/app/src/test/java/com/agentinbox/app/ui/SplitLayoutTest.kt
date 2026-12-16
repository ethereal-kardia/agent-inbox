package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class SplitLayoutTest {
    @Test
    fun phonePortraitCollapsesToSinglePane() {
        val grid = effectiveSplitGrid(2, 2, 360f, 780f, autoFit = true)
        assertEquals(SplitGridSpec(1, 1), grid)
    }

    @Test
    fun phoneLandscapeAllowsTwoSideBySide() {
        val grid = effectiveSplitGrid(2, 2, 780f, 360f, autoFit = true)
        assertEquals(SplitGridSpec(2, 1), grid)
    }

    @Test
    fun tabletPortraitStacksTwoVertically() {
        val grid = effectiveSplitGrid(2, 2, 800f, 1280f, autoFit = true)
        assertEquals(SplitGridSpec(1, 2), grid)
    }

    @Test
    fun tabletLandscapeAllowsTwoByTwo() {
        val grid = effectiveSplitGrid(2, 2, 1280f, 800f, autoFit = true)
        assertEquals(SplitGridSpec(2, 2), grid)
    }

    @Test
    fun configuredGridIsUpperBound() {
        val grid = effectiveSplitGrid(1, 2, 1280f, 800f, autoFit = true)
        assertEquals(SplitGridSpec(1, 2), grid)
    }

    @Test
    fun autoFitDisabledUsesConfiguredGrid() {
        val grid = effectiveSplitGrid(4, 4, 360f, 780f, autoFit = false)
        assertEquals(SplitGridSpec(4, 4), grid)
    }

    @Test
    fun choosePaneSlotUsesActiveSlotThenFirstEmpty() {
        assertEquals(1, choosePaneSlotForThread(listOf("a", ""), 1, 2, "b"))
        // active スロットが空ならそこを使う（仕様: active スロット -> 先頭の空き）
        assertEquals(1, choosePaneSlotForThread(listOf("", ""), 1, 2, "b"))
        assertEquals(0, choosePaneSlotForThread(listOf("a", "b"), 1, 2, "a"))
    }
}
