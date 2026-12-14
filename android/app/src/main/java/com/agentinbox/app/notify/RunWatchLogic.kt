package com.agentinbox.app.notify

import com.agentinbox.app.data.ThreadRunStatus
import com.agentinbox.app.data.parseIsoMillis

/**
 * 前回観測時に走っていて、今回の観測で消えたスレッド＝終了した可能性のある run。
 * 初回観測（previous が空）では何も返さない（起動直後の一斉通知を防ぐ）。
 *
 * B57 以降のワーカーは差分API（finished_only）で終了 run を直接取るので、
 * この関数は旧方式の互換・テスト用に残している。
 */
fun finishedRunCandidates(
    previousActiveIds: Set<String>,
    currentActiveIds: Set<String>
): Set<String> = previousActiveIds - currentActiveIds

/**
 * 通知すべき run を選ぶ。
 * - finished_at が無い（未実行・実行中）ものは対象外
 * - watermark（前回までに処理した終了時刻）以前に終わった run は二重通知防止で除外
 * - 新しい順に並べる
 */
fun runsToNotify(
    finishedRuns: List<ThreadRunStatus>,
    watermarkMillis: Long
): List<ThreadRunStatus> = finishedRuns
    .mapNotNull { run ->
        val finishedAt = run.finishedAt?.let(::parseIsoMillis) ?: return@mapNotNull null
        if (finishedAt <= watermarkMillis) null else run to finishedAt
    }
    .sortedByDescending { it.second }
    .map { it.first }

/**
 * run を一意に識別するキー。同じスレッドでも run が違えば finished_at が違うので、
 * 「スレッド + 終了時刻(ms)」で 1 run = 1 通知 を保証する。
 */
fun runFinishedKey(run: ThreadRunStatus): String? {
    val finishedAt = run.finishedAt?.let(::parseIsoMillis) ?: return null
    return "${run.threadId}@$finishedAt"
}

/**
 * スレッドごとに finished_at が最新の run だけを残す。
 *
 * 通知IDはスレッド単位で1つ（`notificationIdFor`）なので、同じスレッドの複数 run を
 * post すると *最後に post した1件* だけが残る。`runsToNotify` は新しい順に並ぶため、
 * そのまま post すると最古の run の内容（失敗/成功・exit_code）が残り、
 * キュー(N2)で「失敗→成功」と連続した時に「失敗」と通知されてしまう。
 * 最新のみを残して1スレッド=1通知にする（並びは入力順＝新しい順を維持）。
 */
fun latestRunPerThread(runs: List<ThreadRunStatus>): List<ThreadRunStatus> {
    val newest = HashMap<String, Long>()
    for (run in runs) {
        val finishedMs = run.finishedAt?.let(::parseIsoMillis) ?: continue
        val prev = newest[run.threadId]
        if (prev == null || finishedMs > prev) newest[run.threadId] = finishedMs
    }
    return runs.filter { run ->
        val finishedMs = run.finishedAt?.let(::parseIsoMillis)
        finishedMs != null && finishedMs == newest[run.threadId]
    }
}

/** finished_at で一意化する（新しい順のリストはそのまま、重複は先頭を残す）。 */
fun dedupeFinishedRuns(runs: List<ThreadRunStatus>): List<ThreadRunStatus> {
    val seen = HashSet<String>()
    return runs.filter { run ->
        val key = runFinishedKey(run) ?: return@filter false
        seen.add(key)
    }
}

/** watermark(ms) を橋の差分APIが要求する epoch 秒に変換する。 */
fun watermarkSinceSeconds(watermarkMillis: Long): Double = watermarkMillis / 1000.0

/**
 * 通知設定を OFF→ON に戻した時、通知の基準（watermark）を作り直すべきか。
 *
 * OFF の間はワーカーが解除され watermark が止まるため、そのまま再開すると
 * 「OFF 中に終わった run」が全部 `runsToNotify` に載り、ON にした瞬間に
 * 古い完了が一斉通知される（実測: 別スレッド3本の完了で通知対象3件）。
 * 起動直後の初回 emit（previous == null）は切り替えではないので作り直さない
 * （作り直すと、アプリを開く前に終わった正当な完了通知まで落ちる）。
 */
fun shouldRebaselineOnEnable(previousEnabled: Boolean?, enabled: Boolean): Boolean =
    previousEnabled == false && enabled


/**
 * 通知してよいかの判定。画面ON中の抑制（B57）はここに集約する。
 * - 設定OFFなら出さない
 * - アプリが前面なら出さない（見ているので不要）
 * - 画面が点いているなら出さない（ロック画面のポップアップ等で邪魔しない）
 * 抑制した run も watermark は前進させる（後から遅れて通知しない）。
 */
fun shouldPostRunNotification(
    notifyEnabled: Boolean,
    appForeground: Boolean,
    screenInteractive: Boolean
): Boolean = notifyEnabled && !appForeground && !screenInteractive

/** 観測した終了時刻の最大値。watermark は前進のみ。 */
fun advanceWatermark(
    finishedRuns: List<ThreadRunStatus>,
    watermarkMillis: Long
): Long = finishedRuns
    .mapNotNull { run -> run.finishedAt?.let(::parseIsoMillis) }
    .fold(watermarkMillis) { acc, value -> maxOf(acc, value) }

/**
 * 次の観測までの遅延（秒）。実行中 run があるときだけ短く叩く（B57 省電力）。
 * 実行中が無ければ null = 何も積まず 15 分の定期ワーカーに任せる。
 */
fun fastFollowUpDelaySeconds(activeRunCount: Int): Long? =
    if (activeRunCount > 0) FAST_FOLLOW_UP_SECONDS else null

/** 実行中がある間の追いかけ間隔。WorkManager の定期最短15分を待たずに終了を拾う。 */
const val FAST_FOLLOW_UP_SECONDS: Long = 120L

/**
 * 通知の種類。bridge の dispatch は `start_new_session=True` で子プロセスを起動し、
 * このプロセスにシグナルを送るのは cancel / サービス停止だけなので、
 * シグナル由来の終了コードは「失敗した結果」ではなく「止められた」を意味する。
 */
enum class RunNotificationKind { FINISHED, FAILED, INTERRUPTED }

/**
 * 停止・中断で終わった run の終了コード。
 * - -15 / -9: subprocess が返す -SIGTERM / -SIGKILL（bridge の cancel が送るもの）
 * - 143 / 137: シェル経由で現れる 128+signal（SIGTERM / SIGKILL）
 * - 130: Ctrl-C / SIGINT 相当（対話シェルで起動された場合）
 */
val INTERRUPTED_EXIT_CODES: Set<Int> = setOf(-15, -9, 130, 137, 143)

/** 停止・中断で終わった run か（＝ユーザー操作やサービス停止の結果で、失敗ではない）。 */
fun isInterruptedExit(exitCode: Int?): Boolean =
    exitCode != null && exitCode in INTERRUPTED_EXIT_CODES

/**
 * 終了 run の通知種別。exit_code だけで判定する純関数（通知文面のテスト用）。
 *
 * 従来は `ThreadRunStatus.failed()`（exit_code != 0）だけで「失敗」通知を出していたため、
 * スマホから停止ボタンを押した直後に「エージェント失敗（終了コード -15）」が届いていた
 * （実測: cancel した run の exit_code=-15 → failed()=true）。
 * 実行中（理論上 post されない）と exit_code 無しは完了扱いにする。
 */
fun notificationKind(run: ThreadRunStatus): RunNotificationKind {
    val code = run.exitCode
    return when {
        code == null || code == 0 -> RunNotificationKind.FINISHED
        isInterruptedExit(code) -> RunNotificationKind.INTERRUPTED
        else -> RunNotificationKind.FAILED
    }
}

/** スレッドごとに安定した通知 ID（同じスレッドの通知は上書きされる）。 */
fun notificationIdFor(threadId: String): Int = threadId.hashCode()
