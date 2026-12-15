package com.agentinbox.app.notify

import com.agentinbox.app.data.ThreadRunStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** B57: 通知の重複抑止（finished_at で一意化）・画面ON抑制・実行中だけ短い追いかけ。 */
class RunWatchAccuracyTest {

    private fun run(
        id: String,
        finishedAt: String? = null,
        running: Boolean = false,
        exitCode: Int? = 0
    ) = ThreadRunStatus(
        threadId = id,
        agent = "hermes",
        running = running,
        finishedAt = finishedAt,
        exitCode = exitCode
    )

    @Test
    fun runKeyIsThreadAndFinishedAt() {
        val r = run("a", finishedAt = "2026-12-13T01:00:00+00:00")
        assertEquals("a@${1_797_123_600_000L}", runFinishedKey(r))
        assertNull(runFinishedKey(run("a")))
    }

    @Test
    fun dedupeKeepsOneNotificationPerFinishedAt() {
        val runs = listOf(
            run("a", finishedAt = "2026-12-13T02:00:00+00:00"),
            run("a", finishedAt = "2026-12-13T02:00:00+00:00"), // 同じ run の重複
            run("b", finishedAt = "2026-12-13T01:00:00+00:00")
        )
        val picked = dedupeFinishedRuns(runs).map { it.threadId }
        assertEquals(listOf("a", "b"), picked)
    }

    @Test
    fun dedupeKeepsSameThreadDifferentRuns() {
        // dedupe は「同じ run の重複」だけを畳む（別 run は残す）。
        // post 段では latestRunPerThread で1スレッド1通知に落とす（B110）。
        val runs = listOf(
            run("a", finishedAt = "2026-12-13T02:00:00+00:00"),
            run("a", finishedAt = "2026-12-13T01:00:00+00:00")
        )
        assertEquals(2, dedupeFinishedRuns(runs).size)
        assertEquals(1, latestRunPerThread(dedupeFinishedRuns(runs)).size)
    }

    @Test
    fun watermarkAloneSuppressesAlreadyNotifiedRun() {
        val r = run("a", finishedAt = "2026-12-13T01:00:00+00:00")
        val watermark = 1_797_123_600_000L
        assertTrue(runsToNotify(listOf(r), watermark).isEmpty())
        // 同じ run をもう一度観測しても通知対象にならない（差分APIの再取得に耐える）
        assertEquals(0, dedupeFinishedRuns(runsToNotify(listOf(r), watermark)).size)
    }

    @Test
    fun newRunAfterWatermarkIsNotified() {
        val old = run("a", finishedAt = "2026-12-13T01:00:00+00:00")
        val fresh = run("a", finishedAt = "2026-12-13T03:00:00+00:00")
        val picked = runsToNotify(listOf(old, fresh), 1_797_123_600_000L)
        assertEquals(listOf("2026-12-13T03:00:00+00:00"), picked.map { it.finishedAt })
    }

    @Test
    fun screenOnSuppressesNotification() {
        assertFalse(shouldPostRunNotification(true, appForeground = false, screenInteractive = true))
        assertFalse(shouldPostRunNotification(true, appForeground = true, screenInteractive = false))
        assertFalse(shouldPostRunNotification(false, appForeground = false, screenInteractive = false))
        assertTrue(shouldPostRunNotification(true, appForeground = false, screenInteractive = false))
    }

    @Test
    fun fastFollowUpOnlyWhileSomethingIsRunning() {
        assertNull(fastFollowUpDelaySeconds(0))
        assertEquals(FAST_FOLLOW_UP_SECONDS, fastFollowUpDelaySeconds(1))
        assertEquals(FAST_FOLLOW_UP_SECONDS, fastFollowUpDelaySeconds(3))
        assertTrue(FAST_FOLLOW_UP_SECONDS < 15 * 60)
    }

    @Test
    fun activeFetchFailureKeepsFastFollowUpForKnownRunningThreads() {
        // active 取得が失敗（null）しても、前回観測で実行中だったスレッドがあれば
        // 2分追いかけを止めない（15分定期まで通知が遅れるのを防ぐ）。
        assertEquals(1, activeRunCountForFollowUp(activeRunCount = null, previousActiveCount = 1))
        assertEquals(2, activeRunCountForFollowUp(activeRunCount = null, previousActiveCount = 2))
        assertEquals(0, activeRunCountForFollowUp(activeRunCount = null, previousActiveCount = 0))
        // 取得成功時は実際の値だけを使う（減った実行中は増やさない）
        assertEquals(0, activeRunCountForFollowUp(activeRunCount = 0, previousActiveCount = 3))
        assertEquals(1, activeRunCountForFollowUp(activeRunCount = 1, previousActiveCount = 3))
    }

    @Test
    fun watermarkIsPassedToBridgeAsEpochSeconds() {
        assertEquals(1_797_123_600.0, watermarkSinceSeconds(1_797_123_600_000L), 0.0005)
        assertEquals(0.0, watermarkSinceSeconds(0L), 0.0)
    }
}
