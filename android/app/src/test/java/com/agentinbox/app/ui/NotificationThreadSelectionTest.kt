package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * N1: 完了通知のタップでスレッドを開く経路の回帰テスト。
 *
 * cold start では通知タップ（MainActivity.onCreate → selectThread）が
 * DataStore 由来の auth 読み込みより先に届く。旧実装は auth=null の時点で
 * 要求を捨てていたため、認証後は restoreLastThread() が
 * 「前回開いていたスレッド」を開き、タップしたスレッドは開かれなかった。
 */
class NotificationThreadSelectionTest {

    @Test
    fun 修正前の配線ではタップが失われる() {
        // 旧 selectThread() の挙動をそのまま写したもの（auth が無ければ何も残さない）
        var openedThread: String? = null
        val authReady = false
        run {
            if (!authReady) return@run
            openedThread = "hermes:sess-a"
        }
        assertNull(openedThread) // 認証確立後も開く宛先が残っていない＝タップが落ちる
    }

    @Test
    fun auth未確立のタップは認証後に1回だけ適用される() {
        val selection = NotificationThreadSelection()
        selection.hold("hermes:sess-a")
        assertTrue(selection.hasPending())

        assertEquals("hermes:sess-a", selection.takePending())
        // 1回きり（後から restoreLastThread に横取りされない）
        assertNull(selection.takePending())
        assertFalse(selection.hasPending())
    }

    @Test
    fun 一覧へ戻ると保留は破棄される() {
        val selection = NotificationThreadSelection()
        selection.hold("hermes:sess-a")
        selection.clear()
        assertNull(selection.takePending())
    }

    @Test
    fun 新しいタップが古いタップを上書きする() {
        val selection = NotificationThreadSelection()
        selection.hold("hermes:old")
        selection.hold("hermes:new")
        assertEquals("hermes:new", selection.takePending())
    }

    @Test
    fun 空白やnullは保留にしない() {
        val selection = NotificationThreadSelection()
        selection.hold("   ")
        assertNull(selection.takePending())
        selection.hold(null)
        assertNull(selection.takePending())
    }

    @Test
    fun 前後の空白は落として保持する() {
        val selection = NotificationThreadSelection()
        selection.hold("  hermes:sess-a  ")
        assertEquals("hermes:sess-a", selection.takePending())
    }

    @Test
    fun インスタンスごとに独立している() {
        val a = NotificationThreadSelection()
        val b = NotificationThreadSelection()
        a.hold("hermes:a")
        assertNull(b.takePending())
        assertEquals("hermes:a", a.takePending())
    }
}
