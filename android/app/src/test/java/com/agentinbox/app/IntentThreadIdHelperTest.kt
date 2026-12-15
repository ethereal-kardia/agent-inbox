package com.agentinbox.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * B177: 通知/ウィジェットの thread_id extra の一回限り消費。
 *
 * launch Intent の extra は Activity 再生成（uiMode/フォントサイズ変更やプロセス死亡後の復元）で
 * 同じ Intent ごと onCreate に再配信される。読むだけだと通知タップ時のスレッドへ
 * 引き戻されるため、消費ヘルパーは read と clear を必ずセットで行う。
 */
class IntentThreadIdHelperTest {

    @Test
    fun threadIdは1回だけ消費され再配信ではnullになる() {
        val extras = mutableMapOf("thread_id" to "hermes:sess-a")
        val read = { extras["thread_id"] }
        val clear = { extras.remove("thread_id"); Unit }

        // 1回目（通知タップ時）は値が取れて extra も消える
        assertEquals("hermes:sess-a", consumeThreadIdExtra(read, clear))
        assertNull(extras["thread_id"])
        // 2回目（Activity 再生成で同じ launch Intent が再配信された相当）は選択されない
        assertNull(consumeThreadIdExtra(read, clear))
    }

    @Test
    fun 前後の空白は落として返しextraは消す() {
        val extras = mutableMapOf("thread_id" to "  hermes:sess-b  ")
        val got = consumeThreadIdExtra(
            read = { extras["thread_id"] },
            clear = { extras.remove("thread_id"); Unit }
        )
        assertEquals("hermes:sess-b", got)
        assertNull(extras["thread_id"])
    }

    @Test
    fun 空や空白やextra無しは選択しないがclearは呼ばれる() {
        var cleared = 0
        assertNull(
            consumeThreadIdExtra(
                read = { "   " },
                clear = { cleared += 1 }
            )
        )
        assertNull(
            consumeThreadIdExtra(
                read = { null },
                clear = { cleared += 1 }
            )
        )
        assertEquals(2, cleared)
    }
}
