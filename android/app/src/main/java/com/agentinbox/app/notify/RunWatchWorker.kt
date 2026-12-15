package com.agentinbox.app.notify

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import com.agentinbox.app.data.AppStore
import com.agentinbox.app.data.BridgeApiClient
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * 終了した run を通知するワーカー（B50 → B57）。
 *
 * 15分の定期実行に加え、実行中 run があるときだけ 2 分後に単発で追いかける。
 * 終了 run は差分API `GET /runs?finished_only=true&since=<watermark>` で取るので、
 * ポーリング間隔より短く終わった run も拾える（旧方式の「実行中→消えた」判定は使わない）。
 * 重複は「thread_id + finished_at」で一意化し、watermark でも二重通知を防ぐ。
 * アプリ前面・画面ON中は通知せず、watermark だけ前進させる。
 */
class RunWatchWorker(
    appContext: Context,
    params: WorkerParameters
) : CoroutineWorker(appContext, params) {

    companion object {
        // 定期と追いかけの2本が同時に走ると snapshot の read-modify-write が競合するので直列化する。
        private val runLock = Mutex()
    }

    override suspend fun doWork(): Result = runLock.withLock { watchOnce() }

    private suspend fun watchOnce(): Result {
        val store = AppStore(applicationContext)
        val settings = store.appSettingsFlow.first()
        val snapshot = store.runWatchSnapshotFlow.first()
        val auth = store.authFlow.first()
        if (!settings.notifyOnRunFinished) {
            // 設定OFF中は通知しない。ただし watermark を OFF 前のまま残すと、
            // ON に戻した瞬間に「OFF 中に終わった run」が一斉通知される（B116）。
            // この分岐は解除直後に走り切ったワーカーの取りこぼし用の保険。
            // B123: 基準は端末時計ではなく bridge の finished_at から作る。
            // System.currentTimeMillis() を混ぜると、端末時計が bridge より進んでいる時に
            // 「未来の since」が固定され、以後の完了通知が永久に落ちる（自己回復しない）。
            val baselineRuns = auth?.let { a ->
                runCatching {
                    BridgeApiClient.getFinishedRuns(
                        baseUrl = a.baseUrl,
                        accessToken = a.accessToken,
                        sinceSeconds = 0.0,
                        tailLines = 0
                    ).runs
                }.getOrNull()
            }
            val baseline = offlineBaseline(baselineRuns, snapshot.finishedWatermark)
            store.saveRunWatchSnapshot(
                activeThreadIds = snapshot.activeThreadIds,
                finishedWatermark = baseline.watermarkMillis,
                baselineSet = baseline.baselineSet
            )
            return Result.success()
        }
        if (auth == null) return Result.success()

        val finished = runCatching {
            BridgeApiClient.getFinishedRuns(
                baseUrl = auth.baseUrl,
                accessToken = auth.accessToken,
                sinceSeconds = watermarkSinceSeconds(snapshot.finishedWatermark),
                tailLines = 0
            )
        }.getOrElse { return Result.retry() }
        val finishedRuns = finished.runs

        val active = runCatching {
            BridgeApiClient.getActiveRuns(auth.baseUrl, auth.accessToken, tailLines = 0)
        }.getOrNull()

        // 初回観測は基準合わせだけして通知しない（インストール直後の一斉通知を防ぐ）。
        // B110: 同一スレッドで複数 run が終わっている時は最新1件だけ post する。
        // 通知IDはスレッド単位で1つなので、全部 post すると最古の内容が残るうえ
        // 同じスレッドで何度も鳴る（キュー(N2)の連続実行で普通に起きる）。
        val toNotify = if (snapshot.baselineSet) {
            latestRunPerThread(dedupeFinishedRuns(runsToNotify(finishedRuns, snapshot.finishedWatermark)))
        } else {
            emptyList()
        }

        val post = shouldPostRunNotification(
            notifyEnabled = settings.notifyOnRunFinished,
            appForeground = AppForegroundTracker.isForeground,
            screenInteractive = ScreenState.isInteractive(applicationContext)
        )
        if (post) {
            toNotify.forEach { RunNotifications.post(applicationContext, it) }
        }

        store.saveRunWatchSnapshot(
            activeThreadIds = active?.runs?.map { it.threadId }?.toSet()
                ?: snapshot.activeThreadIds,
            finishedWatermark = advanceWatermark(finishedRuns, snapshot.finishedWatermark),
            baselineSet = true
        )

        val activeCount = activeRunCountForFollowUp(
            activeRunCount = active?.runs?.size,
            previousActiveCount = snapshot.activeThreadIds.size
        )
        fastFollowUpDelaySeconds(activeCount)?.let { delay ->
            RunWatchScheduler.scheduleFastFollowUp(applicationContext, delay)
        }
        return Result.success()
    }
}
