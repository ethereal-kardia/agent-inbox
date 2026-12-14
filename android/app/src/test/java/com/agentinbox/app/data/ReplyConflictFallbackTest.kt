package com.agentinbox.app.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B107: 端末の実行中判定が古い時に `/reply` が 409 を返すケース。
 *
 * bridge は二重 dispatch を防ぐため、実 run が居るスレッドへの /reply を 409 で拒否する。
 * 端末側は指示を捨てず /queue に積み直す（N2）。
 */
class ReplyConflictFallbackTest {
    @Test
    fun conflictStatusQueuesInsteadOfDropping() {
        assertTrue(shouldQueueAfterReplyConflict(409))
    }

    @Test
    fun otherClientErrorsStayAsErrors() {
        for (code in listOf(400, 401, 403, 404, 422, 429, 500, 503)) {
            assertFalse("HTTP $code はキューへ回さない", shouldQueueAfterReplyConflict(code))
        }
    }

    @Test
    fun unknownStatusDoesNotQueue() {
        // ネットワーク失敗など status を持たない例外（ApiException(0, ...)）
        assertFalse(shouldQueueAfterReplyConflict(null))
        assertFalse(shouldQueueAfterReplyConflict(0))
    }

    @Test
    fun apiExceptionCarriesTheConflictCode() {
        val err = ApiException(409, """{"detail":"Thread is already running; enqueue with POST /api/v1/threads/{id}/queue"}""")
        assertEquals(409, err.code)
        assertTrue(shouldQueueAfterReplyConflict(err.code))
    }

    @Test
    fun staleIdleDetailRoutesToSendThenFallsBackToQueue() {
        // 端末が idle と誤認している時の最初の判断は SEND_NOW（従来どおり）
        assertEquals(ReplyRoute.SEND_NOW, resolveReplyRoute(isRunActive = false))
        // その SEND_NOW が 409 で返ってきたらキューへ回す＝指示は失われない
        assertTrue(shouldQueueAfterReplyConflict(409))
    }

    @Test
    fun upToDateRunningDetailStillQueuesDirectly() {
        // 正しく running を検知できている時は従来どおり最初から /queue
        assertEquals(ReplyRoute.ENQUEUE, resolveReplyRoute(isRunActive = true))
        // その経路では 409 は起きない（/queue は 202）のでフォールバックは不要
        assertFalse(shouldQueueAfterReplyConflict(202))
    }
}
