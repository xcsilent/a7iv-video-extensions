package com.a7iv.usbtool.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import com.a7iv.usbtool.R
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Foreground service holding a partial wake lock while camera USB backup/patching is in progress,
 * preventing Android from suspending or killing the process mid-transaction.
 */
class UsbTaskService : Service() {

    companion object {
        private const val CHANNEL_ID = "a7iv_usb_task"
        private const val NOTIF_ID = 7041
        private const val EXTRA_TITLE = "title"
        private const val EXTRA_TEXT = "text"
        private val isRunning = AtomicBoolean(false)

        fun start(context: Context, title: String, text: String) {
            try {
                val intent = Intent(context, UsbTaskService::class.java).apply {
                    putExtra(EXTRA_TITLE, title)
                    putExtra(EXTRA_TEXT, text)
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
            } catch (_: Throwable) {
                // Never let OEM/Android 14+ foreground-service restrictions abort an active USB task
            }
        }

        fun update(context: Context, title: String, text: String) {
            if (!isRunning.get()) return
            try {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                nm.notify(NOTIF_ID, buildNotification(context, title, text))
            } catch (_: Throwable) {
            }
        }

        fun stop(context: Context) {
            isRunning.set(false)
            try {
                context.stopService(Intent(context, UsbTaskService::class.java))
            } catch (_: Throwable) {
            }
        }

        private fun ensureChannel(context: Context) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                    val ch = NotificationChannel(
                        CHANNEL_ID,
                        "A7IV USB 任务保活",
                        NotificationManager.IMPORTANCE_LOW
                    ).apply {
                        description = "在相机分区备份、版本或校验器修改期间保持 USB 通信稳定"
                    }
                    nm.createNotificationChannel(ch)
                }
            }
        }

        private fun buildNotification(context: Context, title: String, text: String): Notification {
            ensureChannel(context)
            return NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_usb_notif)
                .setContentTitle(title)
                .setContentText(text)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .build()
        }
    }

    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val title = intent?.getStringExtra(EXTRA_TITLE) ?: "A7IV USB 工具运行中"
        val text = intent?.getStringExtra(EXTRA_TEXT) ?: "请勿拔下 USB 数据线或关闭相机电源"
        val notif = buildNotification(this, title, text)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startForeground(
                    NOTIF_ID,
                    notif,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
                )
            } else {
                startForeground(NOTIF_ID, notif)
            }
        } catch (_: Throwable) {
            isRunning.set(false)
            stopSelf()
            return START_NOT_STICKY
        }
        isRunning.set(true)
        acquireWakeLock()
        return START_NOT_STICKY
    }

    private fun acquireWakeLock() {
        val wl = wakeLock ?: run {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "A7IVUsbTool::UsbTransaction").apply {
                setReferenceCounted(false)
            }.also { wakeLock = it }
        }
        wl.acquire(20 * 60 * 1000L) // 20 min safety cap, renewed on each task start
    }

    override fun onDestroy() {
        isRunning.set(false)
        try {
            wakeLock?.let { if (it.isHeld) it.release() }
        } catch (_: Throwable) {
        }
        wakeLock = null
        super.onDestroy()
    }
}
