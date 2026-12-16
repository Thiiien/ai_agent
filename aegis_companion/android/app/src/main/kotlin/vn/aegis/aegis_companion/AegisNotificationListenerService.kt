package vn.aegis.aegis_companion

import android.app.Notification
import android.content.Context
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

class AegisNotificationListenerService : NotificationListenerService() {
    companion object {
        private const val TAG = "AegisNotifListener"
        private const val MAX_BUFFER_SIZE = 50
        private val lock = Any()
        private val recentBuffer = ArrayDeque<Map<String, Any?>>()

        @Volatile
        private var activeService: AegisNotificationListenerService? = null

        private fun formatUtcIso(epochMillis: Long): String {
            val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
            sdf.timeZone = TimeZone.getTimeZone("UTC")
            return sdf.format(Date(epochMillis))
        }

        private fun safeExtraText(extras: Bundle?, key: String): String {
            return try {
                extras?.getCharSequence(key)?.toString()?.trim() ?: ""
            } catch (_: Exception) {
                ""
            }
        }

        private fun extractRedactedEntry(
            context: Context,
            sbn: StatusBarNotification
        ): Map<String, Any?>? {
            return try {
                val pkg = sbn.packageName ?: return null
                if (pkg == context.packageName) return null
                val notification = sbn.notification ?: return null
                if ((notification.flags and Notification.FLAG_FOREGROUND_SERVICE) != 0) {
                    return null
                }
                val extras = notification.extras
                val rawTitle = safeExtraText(extras, Notification.EXTRA_TITLE)
                val rawBigText = safeExtraText(extras, Notification.EXTRA_BIG_TEXT)
                val rawText = safeExtraText(extras, Notification.EXTRA_TEXT)
                val body = if (rawBigText.isNotEmpty()) rawBigText else rawText
                if (rawTitle.isEmpty() && body.isEmpty()) return null

                val pm = context.packageManager
                val appName = try {
                    val appInfo = pm.getApplicationInfo(pkg, 0)
                    pm.getApplicationLabel(appInfo).toString()
                } catch (_: Exception) {
                    pkg
                }

                mapOf(
                    "notification_key" to sbn.key,
                    "package_name" to pkg,
                    "app_name" to appName,
                    "title" to OtpRedactor.redact(rawTitle),
                    "text" to OtpRedactor.redact(body),
                    "posted_at" to formatUtcIso(sbn.postTime)
                )
            } catch (e: Exception) {
                Log.w(TAG, "Skipping malformed notification", e)
                null
            }
        }

        private fun pushEntry(entry: Map<String, Any?>) {
            val key = entry["notification_key"] as? String
            synchronized(lock) {
                if (!key.isNullOrEmpty()) {
                    recentBuffer.removeAll { (it["notification_key"] as? String) == key }
                }
                recentBuffer.addFirst(entry)
                while (recentBuffer.size > MAX_BUFFER_SIZE) {
                    recentBuffer.removeLast()
                }
            }
        }

        fun readRecentNotifications(
            context: Context,
            limit: Int,
            appFilter: String
        ): Map<String, Any?> {
            val service = activeService
            if (service != null) {
                try {
                    val liveList = service.activeNotifications ?: emptyArray()
                    for (sbn in liveList.sortedBy { it.postTime }) {
                        val parsed = extractRedactedEntry(context, sbn)
                        if (parsed != null) {
                            pushEntry(parsed)
                        }
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "Unable to refresh active notifications", e)
                }
            }

            val needle = appFilter.trim().lowercase(Locale.ROOT)
            val clampedLimit = limit.coerceIn(1, 30)
            val snapshot = synchronized(lock) { recentBuffer.toList() }
            val filtered = snapshot
                .filter { item ->
                    if (needle.isEmpty()) {
                        true
                    } else {
                        val pkg = ((item["package_name"] as? String) ?: "").lowercase(Locale.ROOT)
                        val name = ((item["app_name"] as? String) ?: "").lowercase(Locale.ROOT)
                        pkg.contains(needle) || name.contains(needle)
                    }
                }
                .take(clampedLimit)
                .map { item ->
                    mapOf(
                        "app_name" to item["app_name"],
                        "package_name" to item["package_name"],
                        "title" to item["title"],
                        "text" to item["text"],
                        "posted_at" to item["posted_at"]
                    )
                }

            return mapOf(
                "notifications" to filtered,
                "count" to filtered.size
            )
        }
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        activeService = this
    }

    override fun onListenerDisconnected() {
        if (activeService === this) {
            activeService = null
        }
        super.onListenerDisconnected()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        try {
            if (!MainActivity.isForegroundActive &&
                !AegisNotificationCollectorService.isCollectorEnabled(this)
            ) {
                return
            }
            val entry = extractRedactedEntry(applicationContext, sbn)
            if (entry != null) {
                pushEntry(entry)
            }
        } catch (e: Exception) {
            Log.w(TAG, "Ignoring malformed posted notification", e)
        }
    }
}
