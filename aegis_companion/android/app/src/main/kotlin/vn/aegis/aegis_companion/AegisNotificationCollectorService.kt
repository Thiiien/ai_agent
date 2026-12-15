package vn.aegis.aegis_companion

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

class AegisNotificationCollectorService : Service() {
    companion object {
        const val PREFS_CAPABILITIES = "aegis_companion_capabilities"
        const val KEY_BG_COLLECTOR = "bg_notification_collector_enabled"
        private const val CHANNEL_ID = "aegis_bg_notification_collector"
        private const val NOTIFICATION_ID = 4501

        fun isCollectorEnabled(context: Context): Boolean {
            return context
                .getSharedPreferences(PREFS_CAPABILITIES, Context.MODE_PRIVATE)
                .getBoolean(KEY_BG_COLLECTOR, false)
        }

        fun setCollectorRunning(context: Context, enabled: Boolean) {
            context
                .getSharedPreferences(PREFS_CAPABILITIES, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(KEY_BG_COLLECTOR, enabled)
                .apply()
            val intent = Intent(context, AegisNotificationCollectorService::class.java)
            if (enabled) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
            } else {
                context.stopService(intent)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureNotificationChannel()
        val openAppIntent = Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            openAppIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        val statusNotification = builder
            .setContentTitle("Aegis — Chạy nền gom thông báo")
            .setContentText("Đang giữ kênh gom thông báo (đã tự động che mã OTP).")
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setOngoing(true)
            .setContentIntent(pendingIntent)
            .build()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                statusNotification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            )
        } else {
            startForeground(NOTIFICATION_ID, statusNotification)
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(NotificationManager::class.java) ?: return
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Aegis — Gom thông báo nền",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Hiển thị khi User bật tùy chọn Chạy nền gom thông báo trong Aegis."
            }
            manager.createNotificationChannel(channel)
        }
    }
}
