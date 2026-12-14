package com.agentinbox.app.notify

import com.agentinbox.app.data.ThreadRunStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B110: 1スレッド=1通知への集約。
 *
 * 通知IDはスレッド単位で1つ（`notificationIdFor`）なので、同じスレッドの複数 run を
 * そのまま post すると最後の post だけが残る。キュー(N2)で同一スレッドを連続実行すると
 * 「失敗→成功」でも最古の「失敗」が表示され、しかも同じスレッドで何度も鳴っていた。
 */
class RunNotifyPerThreadTest {

    private fun run(
        id: String,
        finishedAt: String?,
        exitCode: Int? = 0
    ) = ThreadRunStatus(
        threadId = id,
        agent = "hermes",
        running = false,
        finishedAt = finishedAt,
        exitCode = exitCode
    )

    @Test
    fun sameThreadKeepsOnlyNewestRun() {
        val runs = listOf(
            run("a", "2026-12-13T03:00:00+00:00"),
            run("a", "2026-12-13T02:00:00+00:00"),
            run("a", "2026-12-13T01:00:00+00:00")
        )
        val picked = latestRunPerThread(runs)
        assertEquals(1, picked.size)
        assertEquals("2026-12-13T03:00:00+00:00", picked[0].finishedAt)
    }

    @Test
    fun failureFollowedBySuccessNotifiesSuccess() {
        val runs = listOf(
            run("a", "2026-12-13T02:00:00+00:00", exitCode = 0),
            run("a", "2026-12-13T01:00:00+00:00", exitCode = 1)
        )
        // 修正前は newest-first のまま全部 post され、通知スロットには最古（失敗）が残った
        val picked = latestRunPerThread(runs)
        assertEquals(1, picked.size)
        assertFalse(picked[0].failed())
        assertEquals(0, picked[0].exitCode)
    }

    @Test
    fun successFollowedByFailureNotifiesFailure() {
        val runs = listOf(
            run("a", "2026-12-13T02:00:00+00:00", exitCode = 1),
            run("a", "2026-12-13T01:00:00+00:00", exitCode = 0)
        )
        val picked = latestRunPerThread(runs)
        assertEquals(1, picked.size)
        assertTrue(picked[0].failed())
        assertEquals(1, picked[0].exitCode)
    }

    @Test
    fun differentThreadsAreAllKeptAndOrderPreserved() {
        val runs = listOf(
            run("a", "2026-12-13T03:00:00+00:00"),
            run("b", "2026-12-13T02:30:00+00:00"),
            run("a", "2026-12-13T02:00:00+00:00"),
            run("c", "2026-12-13T01:00:00+00:00")
        )
        val picked = latestRunPerThread(runs)
        assertEquals(listOf("a", "b", "c"), picked.map { it.threadId })
        assertEquals("2026-12-13T03:00:00+00:00", picked[0].finishedAt)
    }

    @Test
    fun singleRunIsUnchanged() {
        val only = run("a", "2026-12-13T01:00:00+00:00")
        assertEquals(listOf(only), latestRunPerThread(listOf(only)))
    }

    @Test
    fun runsWithoutFinishedAtAreDropped() {
        val runs = listOf(
            run("a", null, exitCode = null),
            run("b", "2026-12-13T01:00:00+00:00")
        )
        val picked = latestRunPerThread(runs)
        assertEquals(listOf("b"), picked.map { it.threadId })
    }

    @Test
    fun orderIndependentInputStillPicksNewest() {
        // 入力が新しい順でなくても finished_at の最大を残す
        val runs = listOf(
            run("a", "2026-12-13T01:00:00+00:00", exitCode = 1),
            run("a", "2026-12-13T05:00:00+00:00", exitCode = 0)
        )
        val picked = latestRunPerThread(runs)
        assertEquals(listOf("2026-12-13T05:00:00+00:00"), picked.map { it.finishedAt })
    }

    @Test
    fun endToEndPipelineKeepsOneNotificationPerThread() {
        // キュー3連続（失敗→成功→成功）＋別スレッド1件が同じポーリングで観測された想定
        val finished = listOf(
            run("hermes:q", "2026-12-13T01:00:00+00:00", exitCode = 1),
            run("hermes:q", "2026-12-13T01:10:00+00:00", exitCode = 0),
            run("hermes:q", "2026-12-13T01:20:00+00:00", exitCode = 0),
            run("agy:x", "2026-12-13T01:05:00+00:00", exitCode = 0)
        )
        val toNotify = latestRunPerThread(dedupeFinishedRuns(runsToNotify(finished, watermarkMillis = 0L)))
        assertEquals(listOf("hermes:q", "agy:x"), toNotify.map { it.threadId })
        // 同一スレッドの通知は最新（成功）の内容になる
        assertEquals("2026-12-13T01:20:00+00:00", toNotify[0].finishedAt)
        assertFalse(toNotify[0].failed())
        // 1スレッド1通知なので post 回数も 2 回（3回鳴らない）
        assertEquals(2, toNotify.size)
    }

    @Test
    fun watermarkStillSuppressesAlreadyNotifiedRuns() {
        val runs = listOf(
            run("a", "2026-12-13T01:00:00+00:00", exitCode = 1),
            run("a", "2026-12-13T02:00:00+00:00", exitCode = 1)
        )
        // 1件目だけ通知済み（watermark=01:00）→ 残るのは 02:00 のみ
        val watermark = 1_797_123_600_000L // 2026-12-13T01:00:00Z
        val toNotify = latestRunPerThread(dedupeFinishedRuns(runsToNotify(runs, watermark)))
        assertEquals(listOf("2026-12-13T02:00:00+00:00"), toNotify.map { it.finishedAt })
    }
}
