package com.agentinbox.app.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 別スレッドの runStatus が表示中スレッドの実行カード・送信ルート判定に混ざらないこと。
 * スレッド切替直後は前スレッドの runStatus が残り得る（selectThread で clear するが、
 * 実行カード/キュー判定は runStatusForThread でも遮断する）。
 */
class StaleRunStatusTest {
    private fun run(
        threadId: String = "agy:t1",
        running: Boolean = true,
        finishedAt: String? = null,
        exitCode: Int? = null
    ) = ThreadRunStatus(
        threadId = threadId,
        agent = "agy",
        running = running,
        startedAt = "2026-12-12T10:00:00+00:00",
        finishedAt = finishedAt,
        exitCode = exitCode,
        tail = listOf("output")
    )

    @Test
    fun runStatusForThreadKeepsOnlyMatchingThread() {
        val own = run(threadId = "agy:t1")
        val foreign = run(threadId = "agy:other-thread")
        assertSame(own, runStatusForThread(own, "agy:t1"))
        assertNull(runStatusForThread(foreign, "agy:t1"))
        assertNull(runStatusForThread(null, "agy:t1"))
        assertNull(runStatusForThread(own, null))
    }

    @Test
    fun runCardIsNotShownForForeignRunningStatus() {
        val foreign = run(threadId = "agy:other-thread", running = true)
        // 修正前の条件（detailIsRunning || runStatus.isWorthShowing(now)）はここで true になっていた
        assertFalse(
            shouldShowRunCardForThread(
                detailThreadId = "agy:t1",
                detailIsRunning = false,
                runStatus = foreign,
                nowMillis = 0L
            )
        )
        // 自分が見ているスレッドが実行中・終了直後なら表示する
        assertTrue(
            shouldShowRunCardForThread(
                detailThreadId = "agy:t1",
                detailIsRunning = true,
                runStatus = null,
                nowMillis = 0L
            )
        )
        val ownFinished = run(
            threadId = "agy:t1",
            running = false,
            finishedAt = "2026-12-12T10:05:00+00:00",
            exitCode = 0
        )
        assertTrue(
            shouldShowRunCardForThread(
                detailThreadId = "agy:t1",
                detailIsRunning = false,
                runStatus = ownFinished,
                nowMillis = parseIsoMillis("2026-12-12T10:05:30+00:00")!!
            )
        )
        // 自分のスレッドでも終了から時間が経ったら出さない
        assertFalse(
            shouldShowRunCardForThread(
                detailThreadId = "agy:t1",
                detailIsRunning = false,
                runStatus = ownFinished,
                nowMillis = parseIsoMillis("2026-12-12T10:30:00+00:00")!!
            )
        )
    }

    @Test
    fun replyRouteIgnoresForeignRunningStatus() {
        val foreign = run(threadId = "agy:other-thread", running = true)
        // 別スレッドが実行中でも、表示中スレッドが idle なら通常返信（/reply）
        assertEquals(
            ReplyRoute.SEND_NOW,
            resolveReplyRoute(
                isRunActiveForThread(
                    detailStatus = "idle",
                    runStatus = foreign,
                    threadId = "agy:t1"
                )
            )
        )
        // 自分のスレッドの runStatus が running ならキュー経路
        val own = run(threadId = "agy:t1", running = true)
        assertTrue(isRunActiveForThread(detailStatus = "idle", runStatus = own, threadId = "agy:t1"))
        // 詳細の status だけでも実行中と判定する
        assertTrue(isRunActiveForThread(detailStatus = "running", runStatus = null, threadId = "agy:t1"))
        assertFalse(isRunActiveForThread(detailStatus = "idle", runStatus = null, threadId = "agy:t1"))
    }
}
