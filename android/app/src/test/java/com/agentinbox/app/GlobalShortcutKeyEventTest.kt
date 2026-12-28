package com.agentinbox.app

import android.view.KeyEvent
import org.junit.Assert.assertEquals
import org.junit.Test

class GlobalShortcutKeyEventTest {

    @Test
    fun ctrlNKeyDownOpensNewSession() {
        val action = resolveGlobalShortcutKeyAction(
            keyCode = KeyEvent.KEYCODE_N,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            action = KeyEvent.ACTION_DOWN,
            repeatCount = 0,
            isShortcutContextActive = true
        )
        assertEquals(GlobalShortcutKeyAction.NEW_SESSION, action)
    }

    @Test
    fun ctrlWKeyDownClosesActive() {
        val action = resolveGlobalShortcutKeyAction(
            keyCode = KeyEvent.KEYCODE_W,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            action = KeyEvent.ACTION_DOWN,
            repeatCount = 0,
            isShortcutContextActive = true
        )
        assertEquals(GlobalShortcutKeyAction.CLOSE_ACTIVE, action)
    }

    @Test
    fun keyRepeatConsumesWithoutDuplicateTrigger() {
        assertEquals(
            GlobalShortcutKeyAction.CONSUME_ONLY,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_N,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 1,
                isShortcutContextActive = true
            )
        )
        assertEquals(
            GlobalShortcutKeyAction.CONSUME_ONLY,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_W,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 1,
                isShortcutContextActive = true
            )
        )
    }

    @Test
    fun keyUpConsumesEvent() {
        assertEquals(
            GlobalShortcutKeyAction.CONSUME_ONLY,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_N,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_UP,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
    }

    @Test
    fun inactiveContextPassesThrough() {
        assertEquals(
            GlobalShortcutKeyAction.NONE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_N,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = false
            )
        )
    }

    @Test
    fun plainKeyOrExtraModifiersPassThrough() {
        assertEquals(
            GlobalShortcutKeyAction.NONE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_N,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
        assertEquals(
            GlobalShortcutKeyAction.NONE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_W,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = true,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
    }

    @Test
    fun otherCtrlKeysPassThrough() {
        assertEquals(
            GlobalShortcutKeyAction.NONE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_C,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
    }

    @Test
    fun altNAndAltWTriggerShortcuts() {
        assertEquals(
            GlobalShortcutKeyAction.NEW_SESSION,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_N,
                isCtrlPressed = false,
                isAltPressed = true,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
        assertEquals(
            GlobalShortcutKeyAction.CLOSE_ACTIVE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_W,
                isCtrlPressed = false,
                isAltPressed = true,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
    }

    @Test
    fun ctrlAndAltCombinedPassesThrough() {
        assertEquals(
            GlobalShortcutKeyAction.NONE,
            resolveGlobalShortcutKeyAction(
                keyCode = KeyEvent.KEYCODE_W,
                isCtrlPressed = true,
                isAltPressed = true,
                isMetaPressed = false,
                isShiftPressed = false,
                action = KeyEvent.ACTION_DOWN,
                repeatCount = 0,
                isShortcutContextActive = true
            )
        )
    }
}