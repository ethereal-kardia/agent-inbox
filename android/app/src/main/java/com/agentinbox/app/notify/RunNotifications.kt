package com.agentinbox.app.notify

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.agentinbox.app.MainActivity
import com.agentinbox.app.R
import com.agentinbox.app.data.ThreadRunStatus

/** 完了/失敗の端末通知。タップで該当スレッドを開く。 */
object RunNotifications {
    const val CHANNEL_ID = "run_finished"

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            context.getString(R.string.run_notification_channel),
            NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
            description = context.getString(R.string.run_notification_channel_desc)
        }
        manager.createNotificationChannel(channel)
    }

    fun canPost(context: Context): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(
                context,
                android.Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED

    fun post(context: Context, run: ThreadRunStatus) {
        if (!canPost(context)) return
        ensureChannel(context)
        val agent = run.agent?.takeIf { it.isNotBlank() } ?: "agent"
        // 停止（cancel / サービス停止）を「失敗」と表示しない。cancel は exit_code=-15 を
        // 返すため、従来の failed() 判定では停止直後に「エージェント失敗」が届いていた。
        val kind = notificationKind(run)
        val title = context.getString(
            when (kind) {
                RunNotificationKind.FAILED -> R.string.run_notification_failed_title
                RunNotificationKind.INTERRUPTED -> R.string.run_notification_interrupted_title
                RunNotificationKind.FINISHED -> R.string.run_notification_finished_title
            }
        )
        val text = when (kind) {
            RunNotificationKind.FAILED -> context.getString(
                R.string.run_notification_failed_text,
                agent,
                run.threadId,
                run.exitCode ?: -1
            )
            RunNotificationKind.INTERRUPTED -> context.getString(
                R.string.run_notification_interrupted_text,
                agent,
                run.threadId
            )
            RunNotificationKind.FINISHED -> context.getString(
                R.string.run_notification_finished_text,
                agent,
                run.threadId
            )
        }
        val openThread = Intent(context, MainActivity::class.java).apply {
            putExtra("thread_id", run.threadId)
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            notificationIdFor(run.threadId),
            openThread,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_widget_ai)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(pendingIntent)
            .setAutoCancel(true)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .build()
        runCatching {
            NotificationManagerCompat.from(context)
                .notify(notificationIdFor(run.threadId), notification)
        }
    }
}

/** 前面にいる間は通知しないためのフラグ。MainActivity の onStart/onStop が更新する。 */
object AppForegroundTracker {
    @Volatile
    var isForeground: Boolean = false
}

/**
 * 画面が点いているか（B57）。点いている間は通知を出さない。
 * アプリ前面だけでなく、他アプリ使用中・ロック画面復帰直後も含めて抑制する。
 */
object ScreenState {
    fun isInteractive(context: Context): Boolean {
        val power = context.getSystemService(Context.POWER_SERVICE) as? android.os.PowerManager
            ?: return false
        return power.isInteractive
    }
}
