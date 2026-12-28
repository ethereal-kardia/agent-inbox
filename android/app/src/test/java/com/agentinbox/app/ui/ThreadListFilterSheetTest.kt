package com.agentinbox.app.ui

import com.agentinbox.app.data.ThreadSortOrder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ThreadListFilterSheetTest {

    @Test
    fun countSheetActiveFiltersCountsNonDefaultDimensionsIncludingSort() {
        assertEquals(
            0,
            countSheetActiveFilters(
                filter = InboxFilter.ALL,
                selectedLabel = null,
                selectedWorkspace = null,
                selectedAgent = null,
                sortOrder = ThreadSortOrder.RECENT
            )
        )
        assertEquals(
            1,
            countSheetActiveFilters(
                filter = InboxFilter.ALL,
                selectedLabel = null,
                selectedWorkspace = null,
                selectedAgent = null,
                sortOrder = ThreadSortOrder.UNREAD_FIRST
            )
        )
        assertEquals(
            5,
            countSheetActiveFilters(
                filter = InboxFilter.UNREAD,
                selectedLabel = "urgent",
                selectedWorkspace = "/home/kirin/workspace/agent-inbox",
                selectedAgent = "hermes",
                sortOrder = ThreadSortOrder.MOST_MESSAGES
            )
        )
    }

    @Test
    fun shouldShowSearchHistoryOnlyWhenFocusedAndQueryBlankAndHistoryPresent() {
        val history = listOf("bug", "deploy")
        assertFalse(shouldShowSearchHistory("", history, isSearchFocused = false))
        assertTrue(shouldShowSearchHistory("", history, isSearchFocused = true))
        assertTrue(shouldShowSearchHistory("   ", history, isSearchFocused = true))
        assertFalse(shouldShowSearchHistory("bug", history, isSearchFocused = true))
        assertFalse(shouldShowSearchHistory("", emptyList(), isSearchFocused = true))
    }
}