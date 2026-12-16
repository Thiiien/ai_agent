package vn.aegis.aegis_companion

import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.Settings
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID

class AndroidCapabilityHandler(private val activity: Activity) {
    companion object {
        const val REQ_CAPABILITY_PERMISSION = 4201
        const val REQ_POST_NOTIFICATIONS = 4202
        private const val PREFS_CAPABILITIES = "aegis_companion_capabilities"
        private const val KEY_DEVICE_ID = "companion_device_id"
        private const val KEY_BG_COLLECTOR = "bg_notification_collector_enabled"
    }

    private data class CapSpec(
        val id: String,
        val title: String,
        val description: String,
        val riskTier: String,
        val defaultEnabled: Boolean
    )

    private val specs = listOf(
        CapSpec(
            id = "notifications.read",
            title = "Đọc thông báo đến",
            description = "Tóm tắt thông báo ứng dụng mới kèm tự động che mã OTP nhạy cảm.",
            riskTier = "low",
            defaultEnabled = false
        ),
        CapSpec(
            id = "calendar.read",
            title = "Đọc lịch biểu",
            description = "Kiểm tra lịch trình và cuộc hẹn trên lịch hệ thống.",
            riskTier = "low",
            defaultEnabled = false
        ),
        CapSpec(
            id = "calendar.write",
            title = "Tạo sự kiện lịch",
            description = "Thêm sự kiện mới trực tiếp vào lịch hệ thống của máy.",
            riskTier = "medium",
            defaultEnabled = false
        ),
        CapSpec(
            id = "contacts.search",
            title = "Tìm kiếm danh bạ",
            description = "Tra cứu liên hệ cục bộ theo từ khóa tên (không tải toàn bộ danh bạ).",
            riskTier = "low",
            defaultEnabled = false
        ),
        CapSpec(
            id = "alarms.set",
            title = "Báo thức & Hẹn giờ",
            description = "Đặt báo thức và bộ đếm hẹn giờ gốc trên điện thoại.",
            riskTier = "low",
            defaultEnabled = true
        ),
        CapSpec(
            id = "apps.launch",
            title = "Mở ứng dụng & Bản đồ",
            description = "Khởi chạy ứng dụng cài sẵn hoặc mở điều hướng bản đồ.",
            riskTier = "low",
            defaultEnabled = true
        )
    )

    private var pendingPermissionCapabilityId: String? = null
    private var pendingPermissionResult: MethodChannel.Result? = null
    private var pendingCollectorResult: MethodChannel.Result? = null

    fun handleMethodCall(call: MethodCall, result: MethodChannel.Result) {
        try {
            when (call.method) {
                "getDeviceProfile" -> result.success(buildDeviceProfile())
                "getSupportedCapabilities" -> result.success(specs.map { buildDescriptorMap(it) })
                "setCapabilityEnabled" -> {
                    @Suppress("UNCHECKED_CAST")
                    val args = call.arguments as? Map<String, Any?>
                    val capId = (args?.get("id") as? String)?.trim() ?: ""
                    val enabled = (args?.get("enabled") as? Boolean) ?: false
                    val spec = specs.firstOrNull { it.id == capId }
                    if (spec == null) {
                        result.error("UNKNOWN_CAPABILITY", "Không hỗ trợ năng lực $capId", null)
                        return
                    }
                    prefs().edit().putBoolean("cap_enabled_$capId", enabled).apply()
                    result.success(buildDescriptorMap(spec))
                }
                "requestCapabilityPermission" -> {
                    @Suppress("UNCHECKED_CAST")
                    val args = call.arguments as? Map<String, Any?>
                    val capId = (args?.get("id") as? String)?.trim() ?: ""
                    requestPermissionForCapability(capId, result)
                }
                "setBackgroundNotificationCollectorEnabled" -> {
                    @Suppress("UNCHECKED_CAST")
                    val args = call.arguments as? Map<String, Any?>
                    val enabled = (args?.get("enabled") as? Boolean) ?: false
                    setBackgroundNotificationCollectorEnabled(enabled, result)
                }
                "executeAction" -> {
                    @Suppress("UNCHECKED_CAST")
                    val args = call.arguments as? Map<String, Any?>
                    val action = (args?.get("action") as? String)?.trim() ?: ""
                    @Suppress("UNCHECKED_CAST")
                    val actionArgs = (args?.get("arguments") as? Map<String, Any?>) ?: emptyMap()
                    result.success(executeDeviceAction(action, actionArgs))
                }
                else -> result.notImplemented()
            }
        } catch (e: SecurityException) {
            result.error("PERMISSION_DENIED", e.message, null)
        } catch (e: IllegalArgumentException) {
            result.error("INVALID_ARGUMENTS", e.message, null)
        } catch (e: Exception) {
            result.error("ACTION_FAILED", e.message, null)
        }
    }

    fun onRequestPermissionsResult(requestCode: Int): Boolean {
        if (requestCode == REQ_POST_NOTIFICATIONS) {
            if (pendingCollectorResult != null &&
                (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                    hasRuntimePermission(Manifest.permission.POST_NOTIFICATIONS))
            ) {
                completePendingCollectorPermission(
                    AegisNotificationCollectorService.setCollectorRunning(activity, true)
                )
            } else {
                completePendingCollectorPermission(false)
            }
            return true
        }
        if (requestCode != REQ_CAPABILITY_PERMISSION) return false
        completePendingCapabilityPermission()
        return true
    }

    private fun completePendingCapabilityPermission() {
        val capId = pendingPermissionCapabilityId
        val pending = pendingPermissionResult
        pendingPermissionCapabilityId = null
        pendingPermissionResult = null
        if (pending != null && capId != null) {
            val spec = specs.firstOrNull { it.id == capId }
            try {
                if (spec != null) {
                    pending.success(buildDescriptorMap(spec))
                } else {
                    pending.error("UNKNOWN_CAPABILITY", "Không tìm thấy năng lực $capId", null)
                }
            } catch (_: Exception) {
                // Ignore if the Flutter reply channel already detached during activity teardown.
            }
        }
    }

    private fun completePendingCollectorPermission(enabled: Boolean) {
        val pending = pendingCollectorResult
        pendingCollectorResult = null
        if (pending != null) {
            try {
                pending.success(enabled)
            } catch (_: Exception) {
                // Ignore if the Flutter reply channel already detached during activity teardown.
            }
        }
    }

    fun disposePendingPermissions() {
        completePendingCapabilityPermission()
        completePendingCollectorPermission(false)
    }

    private fun setBackgroundNotificationCollectorEnabled(
        enabled: Boolean,
        result: MethodChannel.Result
    ) {
        if (!enabled) {
            completePendingCollectorPermission(false)
            result.success(AegisNotificationCollectorService.setCollectorRunning(activity, false))
            return
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            !hasRuntimePermission(Manifest.permission.POST_NOTIFICATIONS)
        ) {
            completePendingCollectorPermission(
                AegisNotificationCollectorService.isCollectorEnabled(activity)
            )
            pendingCollectorResult = result
            try {
                ActivityCompat.requestPermissions(
                    activity,
                    arrayOf(Manifest.permission.POST_NOTIFICATIONS),
                    REQ_POST_NOTIFICATIONS
                )
            } catch (_: Exception) {
                completePendingCollectorPermission(
                    AegisNotificationCollectorService.setCollectorRunning(activity, false)
                )
            }
            return
        }
        val running = AegisNotificationCollectorService.setCollectorRunning(activity, true)
        completePendingCollectorPermission(running)
        result.success(running)
    }

    private fun prefs() =
        activity.getSharedPreferences(PREFS_CAPABILITIES, Context.MODE_PRIVATE)

    private fun getOrCreateDeviceId(): String {
        val existing = prefs().getString(KEY_DEVICE_ID, null)
        if (!existing.isNullOrBlank()) return existing
        val generated = "android-${UUID.randomUUID().toString().replace("-", "").take(16)}"
        prefs().edit().putString(KEY_DEVICE_ID, generated).apply()
        return generated
    }

    private fun buildDeviceProfile(): Map<String, Any?> {
        val rawName = "${Build.MANUFACTURER} ${Build.MODEL}".trim()
        val deviceName = if (rawName.isNotEmpty()) rawName else "Aegis Android"
        return mapOf(
            "deviceId" to getOrCreateDeviceId(),
            "deviceName" to deviceName,
            "platform" to "android",
            "supportsBackgroundNotificationCollector" to true,
            "backgroundNotificationCollectorEnabled" to
                AegisNotificationCollectorService.isCollectorEnabled(activity)
        )
    }

    private fun isPermissionGranted(capId: String): Boolean {
        return when (capId) {
            "notifications.read" -> isNotificationListenerEnabled()
            "calendar.read" -> hasRuntimePermission(Manifest.permission.READ_CALENDAR)
            "calendar.write" ->
                hasRuntimePermission(Manifest.permission.READ_CALENDAR) &&
                    hasRuntimePermission(Manifest.permission.WRITE_CALENDAR)
            "contacts.search" -> hasRuntimePermission(Manifest.permission.READ_CONTACTS)
            "alarms.set", "apps.launch" -> true
            else -> false
        }
    }

    private fun hasRuntimePermission(permission: String): Boolean {
        return ContextCompat.checkSelfPermission(activity, permission) ==
            PackageManager.PERMISSION_GRANTED
    }

    private fun isNotificationListenerEnabled(): Boolean {
        val enabledListeners = Settings.Secure.getString(
            activity.contentResolver,
            "enabled_notification_listeners"
        ) ?: return false
        return enabledListeners.contains(activity.packageName)
    }

    private fun buildDescriptorMap(spec: CapSpec): Map<String, Any?> {
        val granted = isPermissionGranted(spec.id)
        val enabled = prefs().getBoolean("cap_enabled_${spec.id}", spec.defaultEnabled)
        return mapOf(
            "id" to spec.id,
            "title" to spec.title,
            "description" to spec.description,
            "supportedOnPlatform" to true,
            "enabled" to enabled,
            "permissionGranted" to granted,
            "riskTier" to spec.riskTier
        )
    }

    private fun requestPermissionForCapability(capId: String, result: MethodChannel.Result) {
        val spec = specs.firstOrNull { it.id == capId }
        if (spec == null) {
            result.error("UNKNOWN_CAPABILITY", "Không hỗ trợ năng lực $capId", null)
            return
        }
        if (isPermissionGranted(capId)) {
            result.success(buildDescriptorMap(spec))
            return
        }
        when (capId) {
            "notifications.read" -> {
                val settingsIntent = Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                try {
                    activity.startActivity(settingsIntent)
                } catch (_: ActivityNotFoundException) {
                    // Device lacks a Notification Listener Settings screen; return current descriptor safely.
                }
                result.success(buildDescriptorMap(spec))
            }
            "calendar.read" -> requestRuntimePermissions(
                capId,
                arrayOf(Manifest.permission.READ_CALENDAR),
                result
            )
            "calendar.write" -> requestRuntimePermissions(
                capId,
                arrayOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR),
                result
            )
            "contacts.search" -> requestRuntimePermissions(
                capId,
                arrayOf(Manifest.permission.READ_CONTACTS),
                result
            )
            else -> result.success(buildDescriptorMap(spec))
        }
    }

    private fun requestRuntimePermissions(
        capId: String,
        permissions: Array<String>,
        result: MethodChannel.Result
    ) {
        completePendingCapabilityPermission()
        pendingPermissionCapabilityId = capId
        pendingPermissionResult = result
        try {
            ActivityCompat.requestPermissions(activity, permissions, REQ_CAPABILITY_PERMISSION)
        } catch (e: Exception) {
            pendingPermissionCapabilityId = null
            pendingPermissionResult = null
            throw e
        }
    }

    private fun executeDeviceAction(
        action: String,
        arguments: Map<String, Any?>
    ): Map<String, Any?> {
        if (!isPermissionGranted(action)) {
            throw SecurityException("Chưa cấp quyền hệ thống cho năng lực '$action'.")
        }
        return when (action) {
            "notifications.read" -> {
                val limit = (arguments["limit"] as? Number)?.toInt() ?: 10
                val appFilter = (arguments["app_filter"] as? String) ?: ""
                AegisNotificationListenerService.readRecentNotifications(
                    activity.applicationContext,
                    limit,
                    appFilter
                )
            }
            "calendar.read" -> readCalendarEvents(arguments)
            "calendar.write" -> createCalendarEvent(arguments)
            "contacts.search" -> searchLocalContacts(arguments)
            "alarms.set" -> setAlarmOrTimer(arguments)
            "apps.launch" -> launchAppOrMap(arguments)
            else -> throw IllegalArgumentException("Device Action không được hỗ trợ: $action")
        }
    }

    private fun parseIsoToEpochMillis(raw: String, fallbackMillis: Long): Long {
        val clean = raw.trim()
        if (clean.isEmpty()) return fallbackMillis
        val patterns = listOf(
            "yyyy-MM-dd'T'HH:mm:ss'Z'" to TimeZone.getTimeZone("UTC"),
            "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'" to TimeZone.getTimeZone("UTC"),
            "yyyy-MM-dd'T'HH:mm:ssXXX" to TimeZone.getDefault(),
            "yyyy-MM-dd'T'HH:mm" to TimeZone.getDefault(),
            "yyyy-MM-dd" to TimeZone.getDefault()
        )
        for ((pattern, tz) in patterns) {
            try {
                val sdf = SimpleDateFormat(pattern, Locale.US).apply { timeZone = tz }
                val parsed = sdf.parse(clean)
                if (parsed != null) return parsed.time
            } catch (_: Exception) {
                // Try next ISO format.
            }
        }
        return fallbackMillis
    }

    private fun formatUtcIso(epochMillis: Long): String {
        val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
        sdf.timeZone = TimeZone.getTimeZone("UTC")
        return sdf.format(Date(epochMillis))
    }

    private fun readCalendarEvents(arguments: Map<String, Any?>): Map<String, Any?> {
        val now = System.currentTimeMillis()
        val startMillis = parseIsoToEpochMillis(
            (arguments["date_from"] as? String) ?: "",
            now
        )
        val endMillis = parseIsoToEpochMillis(
            (arguments["date_to"] as? String) ?: "",
            startMillis + 7L * 24L * 3600L * 1000L
        ).coerceAtLeast(startMillis + 60_000L)
        val limit = ((arguments["limit"] as? Number)?.toInt() ?: 10).coerceIn(1, 50)

        val builder = CalendarContract.Instances.CONTENT_URI.buildUpon()
        ContentUris.appendId(builder, startMillis)
        ContentUris.appendId(builder, endMillis)

        val projection = arrayOf(
            CalendarContract.Instances.EVENT_ID,
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.EVENT_LOCATION,
            CalendarContract.Instances.DESCRIPTION
        )

        val events = mutableListOf<Map<String, Any?>>()
        activity.contentResolver.query(
            builder.build(),
            projection,
            null,
            null,
            "${CalendarContract.Instances.BEGIN} ASC"
        )?.use { cursor ->
            while (cursor.moveToNext() && events.size < limit) {
                events.add(
                    mapOf(
                        "event_id" to cursor.getLong(0).toString(),
                        "title" to (cursor.getString(1) ?: ""),
                        "start_time" to formatUtcIso(cursor.getLong(2)),
                        "end_time" to formatUtcIso(cursor.getLong(3)),
                        "location" to (cursor.getString(4) ?: ""),
                        "notes" to (cursor.getString(5) ?: "")
                    )
                )
            }
        }
        return mapOf("events" to events, "count" to events.size)
    }

    private fun findPrimaryWritableCalendarId(): Long {
        val projection = arrayOf(
            CalendarContract.Calendars._ID,
            CalendarContract.Calendars.IS_PRIMARY
        )
        val selection =
            "${CalendarContract.Calendars.CALENDAR_ACCESS_LEVEL} >= ${CalendarContract.Calendars.CAL_ACCESS_CONTRIBUTOR}"
        var fallbackId: Long? = null
        activity.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            projection,
            selection,
            null,
            null
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getLong(0)
                val isPrimary = cursor.getInt(1) == 1
                if (isPrimary) return id
                if (fallbackId == null) fallbackId = id
            }
        }
        return fallbackId ?: throw IllegalStateException("Không tìm thấy lịch hệ thống cho phép ghi.")
    }

    private fun createCalendarEvent(arguments: Map<String, Any?>): Map<String, Any?> {
        val title = ((arguments["title"] as? String) ?: "").trim()
        if (title.isEmpty()) {
            throw IllegalArgumentException("Tiêu đề sự kiện lịch không được để trống.")
        }
        val startRaw = ((arguments["start_time"] as? String) ?: "").trim()
        val startMillis = parseIsoToEpochMillis(startRaw, System.currentTimeMillis() + 3600_000L)
        val endMillis = parseIsoToEpochMillis(
            ((arguments["end_time"] as? String) ?: "").trim(),
            startMillis + 3600_000L
        ).coerceAtLeast(startMillis + 60_000L)
        val location = ((arguments["location"] as? String) ?: "").trim()
        val notes = ((arguments["notes"] as? String) ?: "").trim()

        val calendarId = findPrimaryWritableCalendarId()
        val values = ContentValues().apply {
            put(CalendarContract.Events.CALENDAR_ID, calendarId)
            put(CalendarContract.Events.TITLE, title)
            put(CalendarContract.Events.DTSTART, startMillis)
            put(CalendarContract.Events.DTEND, endMillis)
            put(CalendarContract.Events.EVENT_LOCATION, location)
            put(CalendarContract.Events.DESCRIPTION, notes)
            put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
        }
        val insertedUri = activity.contentResolver.insert(CalendarContract.Events.CONTENT_URI, values)
            ?: throw IllegalStateException("Không thể tạo sự kiện lịch mới.")
        val eventId = insertedUri.lastPathSegment ?: ""
        return mapOf(
            "created" to true,
            "event_id" to eventId,
            "title" to title,
            "start_time" to formatUtcIso(startMillis),
            "end_time" to formatUtcIso(endMillis),
            "location" to location
        )
    }

    private fun searchLocalContacts(arguments: Map<String, Any?>): Map<String, Any?> {
        val query = ((arguments["query"] as? String) ?: "").trim()
        if (query.isEmpty()) {
            throw IllegalArgumentException("Từ khóa tìm kiếm danh bạ không được để trống.")
        }
        val limit = ((arguments["limit"] as? Number)?.toInt() ?: 5).coerceIn(1, 20)
        val contacts = mutableListOf<Map<String, Any?>>()

        val filterUri = Uri.withAppendedPath(
            ContactsContract.Contacts.CONTENT_FILTER_URI,
            Uri.encode(query)
        )
        activity.contentResolver.query(
            filterUri,
            arrayOf(
                ContactsContract.Contacts._ID,
                ContactsContract.Contacts.DISPLAY_NAME_PRIMARY
            ),
            null,
            null,
            "${ContactsContract.Contacts.DISPLAY_NAME_PRIMARY} ASC"
        )?.use { cursor ->
            while (cursor.moveToNext() && contacts.size < limit) {
                val contactId = cursor.getString(0) ?: continue
                val displayName = cursor.getString(1) ?: continue
                val phones = queryContactValues(
                    ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
                    ContactsContract.CommonDataKinds.Phone.CONTACT_ID,
                    ContactsContract.CommonDataKinds.Phone.NUMBER,
                    contactId
                )
                val emails = queryContactValues(
                    ContactsContract.CommonDataKinds.Email.CONTENT_URI,
                    ContactsContract.CommonDataKinds.Email.CONTACT_ID,
                    ContactsContract.CommonDataKinds.Email.ADDRESS,
                    contactId
                )
                contacts.add(
                    mapOf(
                        "display_name" to displayName,
                        "phones" to phones,
                        "emails" to emails
                    )
                )
            }
        }
        return mapOf("contacts" to contacts, "count" to contacts.size)
    }

    private fun queryContactValues(
        uri: Uri,
        contactIdColumn: String,
        valueColumn: String,
        contactId: String
    ): List<String> {
        val values = mutableListOf<String>()
        activity.contentResolver.query(
            uri,
            arrayOf(valueColumn),
            "$contactIdColumn = ?",
            arrayOf(contactId),
            null
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val item = cursor.getString(0)?.trim()
                if (!item.isNullOrEmpty() && !values.contains(item)) {
                    values.add(item)
                }
            }
        }
        return values
    }

    private fun startActivityOrThrow(intent: Intent, unavailableMessage: String) {
        try {
            activity.startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            throw IllegalStateException(unavailableMessage)
        }
    }

    private fun setAlarmOrTimer(arguments: Map<String, Any?>): Map<String, Any?> {
        val kind = ((arguments["kind"] as? String) ?: "alarm").trim().lowercase(Locale.ROOT)
        val label = ((arguments["label"] as? String) ?: "").trim()
        if (kind == "timer") {
            val durationSeconds = ((arguments["duration_seconds"] as? Number)?.toInt() ?: 60)
                .coerceIn(1, 86400)
            val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
                putExtra(AlarmClock.EXTRA_LENGTH, durationSeconds)
                putExtra(AlarmClock.EXTRA_MESSAGE, label)
                putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivityOrThrow(
                intent,
                "Thiết bị không có ứng dụng đồng hồ hỗ trợ đặt hẹn giờ."
            )
            return mapOf(
                "scheduled" to true,
                "kind" to "timer",
                "duration_seconds" to durationSeconds,
                "label" to label
            )
        }

        val hour = ((arguments["hour"] as? Number)?.toInt()
            ?: throw IllegalArgumentException("Cần cung cấp giờ (0-23) cho báo thức."))
            .coerceIn(0, 23)
        val minute = ((arguments["minute"] as? Number)?.toInt() ?: 0).coerceIn(0, 59)
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, hour)
            putExtra(AlarmClock.EXTRA_MINUTES, minute)
            putExtra(AlarmClock.EXTRA_MESSAGE, label)
            putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        startActivityOrThrow(
            intent,
            "Thiết bị không có ứng dụng đồng hồ hỗ trợ đặt báo thức."
        )
        return mapOf(
            "scheduled" to true,
            "kind" to "alarm",
            "hour" to hour,
            "minute" to minute,
            "label" to label
        )
    }

    private fun launchAppOrMap(arguments: Map<String, Any?>): Map<String, Any?> {
        val targetType = ((arguments["target_type"] as? String) ?: "app")
            .trim()
            .lowercase(Locale.ROOT)
        if (targetType == "map") {
            val destination = ((arguments["destination"] as? String) ?: "").trim()
            val geoUri = if (destination.isEmpty()) {
                Uri.parse("geo:0,0")
            } else {
                Uri.parse("geo:0,0?q=${Uri.encode(destination)}")
            }
            val mapIntent = Intent(Intent.ACTION_VIEW, geoUri).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            val resolvedTarget = try {
                activity.startActivity(mapIntent)
                geoUri.toString()
            } catch (_: ActivityNotFoundException) {
                val webUri = Uri.parse(
                    "https://www.google.com/maps/search/?api=1&query=${Uri.encode(destination)}"
                )
                val webFallback = Intent(Intent.ACTION_VIEW, webUri).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivityOrThrow(
                    webFallback,
                    "Thiết bị không có ứng dụng bản đồ hoặc trình duyệt để mở chỉ đường."
                )
                webUri.toString()
            }
            return mapOf(
                "launched" to true,
                "target_type" to "map",
                "resolved_target" to resolvedTarget
            )
        }

        val explicitUrl = ((arguments["url"] as? String) ?: "").trim()
        if (explicitUrl.isNotEmpty()) {
            val parsed = Uri.parse(explicitUrl)
            val scheme = parsed.scheme?.lowercase(Locale.ROOT) ?: ""
            if (scheme.isEmpty() || scheme == "javascript" || scheme == "file") {
                throw IllegalArgumentException("Liên kết mở ứng dụng không an toàn.")
            }
            val viewIntent = Intent(Intent.ACTION_VIEW, parsed).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivityOrThrow(
                viewIntent,
                "Thiết bị không có ứng dụng hoặc trình duyệt hỗ trợ mở liên kết này."
            )
            return mapOf(
                "launched" to true,
                "target_type" to "app",
                "resolved_target" to explicitUrl
            )
        }

        val appQuery = ((arguments["app_name_or_id"] as? String) ?: "").trim()
        if (appQuery.isEmpty()) {
            throw IllegalArgumentException("Tên hoặc mã ứng dụng cần mở không được để trống.")
        }
        val pm = activity.packageManager
        val directIntent = pm.getLaunchIntentForPackage(appQuery)
        if (directIntent != null) {
            directIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            startActivityOrThrow(
                directIntent,
                "Không thể khởi chạy ứng dụng '$appQuery' trên thiết bị."
            )
            return mapOf(
                "launched" to true,
                "target_type" to "app",
                "resolved_target" to appQuery
            )
        }

        val needle = appQuery.lowercase(Locale.ROOT)
        val launcherQuery = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val activities = pm.queryIntentActivities(launcherQuery, 0)
        val matched = activities.firstOrNull { info ->
            val label = info.loadLabel(pm).toString().lowercase(Locale.ROOT)
            val pkg = info.activityInfo.packageName.lowercase(Locale.ROOT)
            label.contains(needle) || pkg.contains(needle)
        } ?: throw IllegalArgumentException("Không tìm thấy ứng dụng cài sẵn khớp với '$appQuery'.")

        val resolvedPkg = matched.activityInfo.packageName
        val launchIntent = pm.getLaunchIntentForPackage(resolvedPkg)
            ?: throw IllegalStateException("Không thể khởi chạy ứng dụng '$resolvedPkg'.")
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        startActivityOrThrow(
            launchIntent,
            "Không thể khởi chạy ứng dụng '$resolvedPkg' trên thiết bị."
        )
        return mapOf(
            "launched" to true,
            "target_type" to "app",
            "resolved_target" to resolvedPkg
        )
    }
}
