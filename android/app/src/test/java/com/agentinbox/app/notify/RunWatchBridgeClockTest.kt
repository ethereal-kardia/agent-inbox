package com.agentinbox.app.notify

import com.agentinbox.app.data.ThreadRunStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B123: N1 の watermark を「bridge 時計」に統一する回帰テスト。
 *
 * watermark は bridge が返す `finished_at`（bridge の epoch 秒）とだけ比較される。
 * 基準（OFF 中・OFF→ON 時・初回）を端末時計 `System.currentTimeMillis()` で作ると、
 * 端末時計が bridge より進んでいる時に `since` が未来になり、
 * `GET /runs?finished_only=true&since=` が常に 0 件を返す
 * （実測: 隔離bridge :8766 で newest finished_at より 0.001 秒先の since でも total=0）。
 * watermark は advanceWatermark = max のみで自分では戻らないため、通知は永久に止まる。
 */
class RunWatchBridgeClockTest {

    private val bridgeNewest = 1_797_220_440_000L
    private val deviceSkewMillis = 3 * 60 * 60 * 1000L // 端末時計が3時間進んでいる

    private fun run(id: String, finishedAtMillis: Long) = ThreadRunStatus(
        threadId = id,
        agent = "hermes",
        running = false,
        finishedAt = java.time.Instant.ofEpochMilli(finishedAtMillis).toString(),
        exitCode = 0
    )

    /** 端末時計を基準にすると、bridge 時計の完了が全部「過去」として捨てられる（旧挙動の証拠）。 */
    @Test
    fun deviceClockWatermarkSilencesLaterRuns() {
        val deviceNow = bridgeNewest + deviceSkewMillis
        val laterRun = run("hermes:a", bridgeNewest + 60_000)
        assertEquals(0, runsToNotify(listOf(laterRun), deviceNow).size)
    }

    /** bridge の finished_at を基準にすれば、端末時計が進んでいても通知される（修正後）。 */
    @Test
    fun bridgeBaselineKeepsNotificationsAliveUnderSkew() {
        val laterRun = run("hermes:a", bridgeNewest + 60_000)
        val baseline = offlineBaseline(listOf(run("hermes:z", bridgeNewest)), fallbackWatermarkMillis = 0L)
        assertEquals(bridgeNewest, baseline.watermarkMillis)
        assertEquals(1, runsToNotify(listOf(laterRun), baseline.watermarkMillis).size)
    }

    /** 端末時計で壊れた watermark（未来）が残っていても、bridge 時計へ戻る（自己回復）。 */
    @Test
    fun offlineBaselineResetsSkewedWatermarkToBridgeClock() {
        val skewed = bridgeNewest + deviceSkewMillis
        val baseline = offlineBaseline(listOf(run("hermes:z", bridgeNewest)), fallbackWatermarkMillis = skewed)
        assertTrue(baseline.baselineSet)
        assertEquals(bridgeNewest, baseline.watermarkMillis)
        assertTrue(baseline.watermarkMillis < skewed)
        // 壊れた watermark のままなら通知されない run が、修正後は通知対象になる
        val laterRun = run("hermes:a", bridgeNewest + 60_000)
        assertEquals(0, runsToNotify(listOf(laterRun), skewed).size)
        assertEquals(1, runsToNotify(listOf(laterRun), baseline.watermarkMillis).size)
    }

    /** bridge が取れない時は据え置き＋baselineSet=false（次の観測で基準合わせから）。 */
    @Test
    fun offlineBaselineWithoutBridgeDefersToNextObservation() {
        val baseline = offlineBaseline(bridgeRuns = null, fallbackWatermarkMillis = 12345L)
        assertFalse(baseline.baselineSet)
        assertEquals(12345L, baseline.watermarkMillis)
    }

    /** 履歴が空（まだ1本も終わっていない）なら据え置きで baseline 済み。 */
    @Test
    fun offlineBaselineWithEmptyHistoryKeepsWatermark() {
        val baseline = offlineBaseline(emptyList(), fallbackWatermarkMillis = 0L)
        assertTrue(baseline.baselineSet)
        assertEquals(0L, baseline.watermarkMillis)
    }

    /** 基準は最新の finished_at（bridge 時計）。古い run を基準にしない。 */
    @Test
    fun baselineUsesNewestBridgeFinishTime() {
        val oldest = run("hermes:a", bridgeNewest - 7_200_000)
        val newer = run("hermes:b", bridgeNewest - 60_000)
        val newest = run("hermes:c", bridgeNewest)
        assertEquals(bridgeNewest, maxFinishedAt(listOf(oldest, newer, newest), 0L))
        // finished_at を持たない run は無視する（実行中・不明）
        val running = ThreadRunStatus(threadId = "hermes:d", agent = "hermes", running = true)
        assertEquals(bridgeNewest, maxFinishedAt(listOf(running, newest), 0L))
    }
}
