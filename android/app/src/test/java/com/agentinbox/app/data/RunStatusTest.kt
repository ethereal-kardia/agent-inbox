package com.agentinbox.app.data

import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RunStatusTest {
    private val json = Json { ignoreUnknownKeys = true }

    private fun status(
        running: Boolean,
        startedAt: String? = "2026-12-12T10:00:00+00:00",
        finishedAt: String? = null,
        exitCode: Int? = null,
        elapsedSeconds: Double = 0.0,
        tail: List<String> = emptyList()
    ) = ThreadRunStatus(
        threadId = "agy:t1",
        agent = "agy",
        running = running,
        startedAt = startedAt,
        finishedAt = finishedAt,
        exitCode = exitCode,
        elapsedSeconds = elapsedSeconds,
        tail = tail
    )

    @Test
    fun parsesBridgePayload() {
        val payload = """
            {"thread_id":"agy:t1","agent":"agy","running":true,"pid":4321,
             "started_at":"2026-12-12T10:00:00+00:00","finished_at":null,
             "elapsed_seconds":12.5,"exit_code":null,
             "tail":["compiling","running tests"],"log_path":"/tmp/x.log","workspace":"/tmp"}
        """.trimIndent()
        val run = json.decodeFromString(ThreadRunStatus.serializer(), payload)
        assertEquals("agy:t1", run.threadId)
        assertTrue(run.running)
        assertEquals(4321, run.pid)
        assertEquals(12.5, run.elapsedSeconds, 0.001)
        assertEquals("running tests", run.latestLine())
        assertEquals("/tmp/x.log", run.logPath)
    }

    @Test
    fun formatElapsedSwitchesToHours() {
        assertEquals("00:00", formatElapsed(0))
        assertEquals("01:05", formatElapsed(65))
        assertEquals("59:59", formatElapsed(3599))
        assertEquals("1:00:00", formatElapsed(3600))
        assertEquals("1:02:05", formatElapsed(3725))
        assertEquals("00:00", formatElapsed(-5))
    }

    @Test
    fun elapsedLabelUsesTruncatedSeconds() {
        assertEquals("00:09", status(running = true, elapsedSeconds = 9.9).elapsedLabel())
        assertEquals("1:01:01", status(running = true, elapsedSeconds = 3661.4).elapsedLabel())
    }

    @Test
    fun latestLineIgnoresBlankTail() {
        assertNull(status(running = true).latestLine())
        assertEquals("b", status(running = true, tail = listOf("a", "  ", "b")).latestLine())
    }

    @Test
    fun failedOnlyWhenFinishedWithNonZeroExit() {
        assertFalse(status(running = true, exitCode = null).failed())
        assertFalse(status(running = false, exitCode = 0).failed())
        assertFalse(status(running = false, exitCode = null).failed())
        // 停止は失敗ではない（B112 の通知と同じ扱いを実行カードにも適用した B121）
        assertFalse(status(running = false, exitCode = -15).failed())
        assertTrue(status(running = false, exitCode = 1).failed())
    }

    @Test
    fun liveElapsedUsesWallClockFromStartedAt() {
        val run = status(running = true, startedAt = "2026-12-12T10:00:00+00:00", elapsedSeconds = 1.0)
        val now = parseIsoMillis("2026-12-12T10:01:30+00:00")!!
        assertEquals(90L, liveElapsedSeconds(run, now))
        // startedAt が壊れている時はサーバの elapsed に落ちる
        val broken = status(running = true, startedAt = "not-a-date", elapsedSeconds = 42.0)
        assertEquals(42L, liveElapsedSeconds(broken, now))
    }

    @Test
    fun cardShowsWhileRunningAndBrieflyAfterFinish() {
        val running = status(running = true)
        assertTrue(running.isWorthShowing(0L))

        val finished = status(
            running = false,
            finishedAt = "2026-12-12T10:05:00+00:00",
            exitCode = 0
        )
        val finishedMs = parseIsoMillis("2026-12-12T10:05:00+00:00")!!
        assertTrue(finished.isWorthShowing(finishedMs + 60_000L))
        assertFalse(finished.isWorthShowing(finishedMs + 300_000L))
        assertFalse(status(running = false).isWorthShowing(finishedMs))
        assertFalse((null as ThreadRunStatus?).isWorthShowing(finishedMs))
    }
}
