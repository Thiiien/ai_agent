package vn.aegis.aegis_companion

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothManager
import android.bluetooth.le.BluetoothLeScanner
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.annotation.RequiresApi
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URI
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.atomic.AtomicInteger

class NearbyDeviceScanner(private val activity: Activity) : EventChannel.StreamHandler {
    companion object {
        const val METHOD_CHANNEL = "vn.aegis.companion/nearby_scanner"
        const val EVENT_CHANNEL = "vn.aegis.companion/nearby_scanner_events"
        const val REQ_NEARBY_SCAN_PERMISSIONS = 4301

        const val MIN_DURATION_MS = 3_000L
        const val DEFAULT_DURATION_MS = 9_000L
        const val MAX_DURATION_MS = 15_000L

        private const val SSDP_ADDRESS = "239.255.255.250"
        private const val SSDP_PORT = 1900
        private const val SSDP_WINDOW_MS = 2_000L
        private const val SSDP_SOCKET_TIMEOUT_MS = 400
        private const val EMIT_THROTTLE_MS = 250L

        private val BLE_BASE_UUID_REGEX = Regex(
            "^0000([0-9a-f]{4})-0000-1000-8000-00805f9b34fb$"
        )

        private val NSD_SERVICE_TYPES = listOf(
            "_googlecast._tcp.",
            "_esphomelib._tcp.",
            "_hue._tcp.",
            "_wled._tcp.",
            "_hap._tcp.",
            "_matter._tcp.",
            "_shelly._tcp.",
            "_http._tcp."
        )

        internal data class SsdpHit(
            val id: String,
            val displayName: String,
            val host: String,
            val port: Int?,
            val serviceType: String,
            val txtRecords: Map<String, String>
        )

        internal fun clampDurationMs(rawMs: Long?): Long {
            val value = rawMs ?: DEFAULT_DURATION_MS
            return value.coerceIn(MIN_DURATION_MS, MAX_DURATION_MS)
        }

        internal fun normalizeBleUuid(rawUuid: String): String {
            val clean = rawUuid.trim().lowercase(Locale.ROOT)
            if (clean.isEmpty()) return ""
            val match = BLE_BASE_UUID_REGEX.matchEntire(clean)
            if (match != null) {
                return match.groupValues[1]
            }
            if (clean.startsWith("0x") && clean.length == 6) {
                return clean.substring(2)
            }
            return clean
        }

        internal fun normalizeMdnsServiceType(raw: String): String {
            var clean = raw.trim().lowercase(Locale.ROOT)
            if (clean.endsWith(".local.")) {
                clean = clean.removeSuffix(".local.")
            } else if (clean.endsWith(".local")) {
                clean = clean.removeSuffix(".local")
            }
            while (clean.endsWith(".")) {
                clean = clean.dropLast(1)
            }
            return clean
        }

        internal fun parseSsdpResponse(rawPacket: String, sourceAddress: String): SsdpHit? {
            val headers = mutableMapOf<String, String>()
            for (line in rawPacket.lines()) {
                val sep = line.indexOf(':')
                if (sep <= 0) continue
                val key = line.substring(0, sep).trim().lowercase(Locale.ROOT)
                val value = line.substring(sep + 1).trim()
                if (key.isNotEmpty() && value.isNotEmpty()) {
                    headers[key] = value
                }
            }
            if (headers.isEmpty()) return null

            val location = headers["location"].orEmpty()
            val st = headers["st"].orEmpty().ifBlank { headers["nt"].orEmpty() }
            val server = headers["server"].orEmpty()
            val usn = headers["usn"].orEmpty()

            var host = sourceAddress.trim()
            var port: Int? = null
            if (location.isNotBlank()) {
                try {
                    val uri = URI(location)
                    if (!uri.host.isNullOrBlank()) {
                        host = uri.host
                    }
                    port = when {
                        uri.port > 0 -> uri.port
                        uri.scheme.equals("https", ignoreCase = true) -> 443
                        uri.scheme.equals("http", ignoreCase = true) -> 80
                        else -> null
                    }
                } catch (_: Exception) {
                    // Keep packet source address when LOCATION URI is malformed.
                }
            }
            if (host.isBlank()) return null

            val normalizedSt = st.trim().lowercase(Locale.ROOT).ifBlank { "upnp:rootdevice" }
            val serviceType = "ssdp:$normalizedSt"
            val displayName = extractSsdpDisplayName(server, st, host)
            val txt = linkedMapOf<String, String>()
            if (location.isNotBlank()) txt["location"] = location
            if (server.isNotBlank()) txt["server"] = server
            if (usn.isNotBlank()) txt["usn"] = usn

            val id = if (port != null) "wifi:ssdp:$host:$port" else "wifi:ssdp:$host"
            return SsdpHit(
                id = id,
                displayName = displayName,
                host = host,
                port = port,
                serviceType = serviceType,
                txtRecords = txt
            )
        }

        private fun extractSsdpDisplayName(server: String, st: String, host: String): String {
            val cleanServer = server.trim()
            if (cleanServer.isNotEmpty()) {
                // Take the trailing product token when SERVER has OS/UPnP/Product segments.
                val tokens = cleanServer.split(Regex("\\s+")).filter { it.isNotBlank() }
                val candidate = tokens.lastOrNull { token ->
                    val lower = token.lowercase(Locale.ROOT)
                    !lower.startsWith("upnp/") && !lower.startsWith("linux/")
                } ?: cleanServer
                return candidate.take(64)
            }
            if (st.contains(":device:")) {
                val part = st.substringAfter(":device:").substringBefore(":").trim()
                if (part.isNotEmpty()) return part
            }
            return host
        }
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val ioExecutor: ExecutorService = Executors.newFixedThreadPool(2) { runnable ->
        Thread(runnable, "aegis-nearby-scanner").apply { isDaemon = true }
    }
    private val scanGeneration = AtomicInteger(0)

    @Volatile
    private var eventSink: EventChannel.EventSink? = null

    @Volatile
    private var isDisposed = false

    private var waitingForPermissions = false
    private var pendingDurationMs: Long = 0L
    private var scanStartedAtMs = 0L
    private var activeDurationMs = DEFAULT_DURATION_MS

    private var wifiState = "idle"
    private var wifiMessage = ""
    private var bluetoothState = "idle"
    private var bluetoothMessage = ""

    private val discoveredLock = Any()
    private val discoveredDevices = LinkedHashMap<String, MutableMap<String, Any?>>()
    private var emitScheduled = false

    private val activeNsdListeners = mutableListOf<NsdManager.DiscoveryListener>()
    private val activeServiceInfoCallbacks = mutableListOf<Any>()
    private val nsdResolveQueue = ArrayDeque<Pair<Int, NsdServiceInfo>>()
    private var nsdResolveInFlight = false

    private var activeBleScanner: BluetoothLeScanner? = null
    private var activeBleCallback: ScanCallback? = null

    @Volatile
    private var activeSsdpSocket: DatagramSocket? = null

    @Volatile
    private var activeMulticastLock: WifiManager.MulticastLock? = null

    private var activeSsdpFuture: Future<*>? = null
    private var stopTimerRunnable: Runnable? = null
    private var emitThrottleRunnable: Runnable? = null

    override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
        eventSink = events
    }

    override fun onCancel(arguments: Any?) {
        eventSink = null
        stopScanInternal(emitDone = false)
    }

    fun handleMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "startScan" -> {
                @Suppress("UNCHECKED_CAST")
                val args = call.arguments as? Map<String, Any?>
                val rawDuration = (args?.get("durationMs") as? Number)?.toLong()
                val durationMs = clampDurationMs(rawDuration)
                startScan(durationMs)
                result.success(null)
            }
            "stopScan" -> {
                stopScanInternal(emitDone = true)
                result.success(null)
            }
            else -> result.notImplemented()
        }
    }

    fun startScan(durationMs: Long = DEFAULT_DURATION_MS) {
        if (isDisposed) return
        val bounded = clampDurationMs(durationMs)
        stopScanInternal(emitDone = false)

        val missingPermissions = collectMissingRuntimePermissions()
        if (missingPermissions.isNotEmpty()) {
            waitingForPermissions = true
            pendingDurationMs = bounded
            try {
                ActivityCompat.requestPermissions(
                    activity,
                    missingPermissions.toTypedArray(),
                    REQ_NEARBY_SCAN_PERMISSIONS
                )
                return
            } catch (_: Exception) {
                waitingForPermissions = false
                pendingDurationMs = 0L
            }
        }

        beginBoundedScan(bounded)
    }

    fun onRequestPermissionsResult(requestCode: Int): Boolean {
        if (requestCode != REQ_NEARBY_SCAN_PERMISSIONS || !waitingForPermissions) {
            return false
        }
        waitingForPermissions = false
        val duration = if (pendingDurationMs > 0L) pendingDurationMs else DEFAULT_DURATION_MS
        pendingDurationMs = 0L
        if (!isDisposed) {
            beginBoundedScan(duration)
        }
        return true
    }

    fun stopScan() {
        stopScanInternal(emitDone = true)
    }

    fun dispose() {
        isDisposed = true
        eventSink = null
        stopScanInternal(emitDone = false)
        ioExecutor.shutdownNow()
    }

    private fun collectMissingRuntimePermissions(): List<String> {
        val needed = linkedSetOf<String>()
        val hasBleFeature = activity.packageManager.hasSystemFeature(
            PackageManager.FEATURE_BLUETOOTH_LE
        )

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            needed.add(Manifest.permission.NEARBY_WIFI_DEVICES)
        }
        if (hasBleFeature) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                needed.add(Manifest.permission.BLUETOOTH_SCAN)
                needed.add(Manifest.permission.BLUETOOTH_CONNECT)
            } else {
                needed.add(Manifest.permission.ACCESS_FINE_LOCATION)
            }
        }

        return needed.filter { permission ->
            ContextCompat.checkSelfPermission(activity, permission) !=
                PackageManager.PERMISSION_GRANTED
        }
    }

    private fun hasWifiNearbyPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return true
        }
        return ContextCompat.checkSelfPermission(
            activity,
            Manifest.permission.NEARBY_WIFI_DEVICES
        ) == PackageManager.PERMISSION_GRANTED
    }

    private fun hasBleScanPermission(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(
                activity,
                Manifest.permission.BLUETOOTH_SCAN
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            ContextCompat.checkSelfPermission(
                activity,
                Manifest.permission.ACCESS_FINE_LOCATION
            ) == PackageManager.PERMISSION_GRANTED
        }
    }

    private fun hasBleConnectPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) {
            return true
        }
        return ContextCompat.checkSelfPermission(
            activity,
            Manifest.permission.BLUETOOTH_CONNECT
        ) == PackageManager.PERMISSION_GRANTED
    }

    private fun beginBoundedScan(durationMs: Long) {
        val generation = scanGeneration.incrementAndGet()
        scanStartedAtMs = SystemClock.elapsedRealtime()
        activeDurationMs = durationMs
        synchronized(discoveredLock) {
            discoveredDevices.clear()
            emitScheduled = false
        }

        startWifiDiscovery(generation)
        startBleDiscovery(generation)

        val anyScanning = wifiState == "scanning" || bluetoothState == "scanning"
        if (!anyScanning) {
            emitSnapshot(isScanning = false, isDone = true)
            return
        }

        emitSnapshot(isScanning = true, isDone = false, expectedGeneration = generation)
        val stopTask = Runnable {
            if (scanGeneration.get() == generation) {
                stopScanInternal(emitDone = true)
            }
        }
        stopTimerRunnable = stopTask
        mainHandler.postDelayed(stopTask, durationMs)
    }

    private fun startWifiDiscovery(generation: Int) {
        val wifiManager = activity.applicationContext.getSystemService(
            Context.WIFI_SERVICE
        ) as? WifiManager
        val nsdManager = activity.applicationContext.getSystemService(
            Context.NSD_SERVICE
        ) as? NsdManager

        if (!hasWifiNearbyPermission()) {
            wifiState = "permission_denied"
            wifiMessage = "Chưa cấp quyền tìm thiết bị Wi-Fi lân cận."
            return
        }
        if (wifiManager == null || nsdManager == null) {
            wifiState = "unavailable"
            wifiMessage = "Thiết bị không hỗ trợ quét mạng cục bộ Wi-Fi."
            return
        }
        val wifiEnabled = try {
            wifiManager.isWifiEnabled
        } catch (_: SecurityException) {
            true
        }
        if (!wifiEnabled) {
            wifiState = "disabled"
            wifiMessage = "Wi-Fi đang tắt."
            return
        }

        wifiState = "scanning"
        wifiMessage = ""

        for (serviceType in NSD_SERVICE_TYPES) {
            val listener = createNsdDiscoveryListener(nsdManager, generation)
            try {
                nsdManager.discoverServices(
                    serviceType,
                    NsdManager.PROTOCOL_DNS_SD,
                    listener
                )
                activeNsdListeners.add(listener)
            } catch (_: Exception) {
                // Continue with remaining service types if one fails to register.
            }
        }

        activeSsdpFuture = ioExecutor.submit {
            runBoundedSsdpSearch(wifiManager, generation)
        }
    }

    private fun createNsdDiscoveryListener(
        nsdManager: NsdManager,
        generation: Int
    ): NsdManager.DiscoveryListener {
        return object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(regType: String?) {}
            override fun onStartDiscoveryFailed(serviceType: String?, errorCode: Int) {
                try {
                    nsdManager.stopServiceDiscovery(this)
                } catch (_: Exception) {
                }
            }

            override fun onStopDiscoveryFailed(serviceType: String?, errorCode: Int) {}
            override fun onDiscoveryStopped(serviceType: String?) {}
            override fun onServiceLost(serviceInfo: NsdServiceInfo?) {}

            override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                if (scanGeneration.get() != generation || isDisposed) return
                recordUnresolvedNsdService(serviceInfo, generation)
                resolveNsdService(nsdManager, serviceInfo, generation)
            }
        }
    }

    private fun recordUnresolvedNsdService(serviceInfo: NsdServiceInfo, generation: Int) {
        val rawName = serviceInfo.serviceName?.trim().orEmpty()
        val normalizedType = normalizeMdnsServiceType(serviceInfo.serviceType.orEmpty())
        if (rawName.isEmpty() || normalizedType.isEmpty()) return
        val id = "wifi:$normalizedType:${rawName.lowercase(Locale.ROOT)}"
        upsertDevice(
            generation = generation,
            id = id,
            transport = "wifi",
            displayName = rawName,
            host = null,
            port = null,
            serviceType = normalizedType,
            rssi = null,
            serviceUuids = emptyList(),
            manufacturerIds = emptyList(),
            txtRecords = emptyMap()
        )
    }

    private fun resolveNsdService(
        nsdManager: NsdManager,
        serviceInfo: NsdServiceInfo,
        generation: Int
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            resolveNsdServiceApi34(nsdManager, serviceInfo, generation)
        } else {
            enqueueLegacyNsdResolve(nsdManager, serviceInfo, generation)
        }
    }

    @RequiresApi(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    private fun resolveNsdServiceApi34(
        nsdManager: NsdManager,
        serviceInfo: NsdServiceInfo,
        generation: Int
    ) {
        lateinit var callback: NsdManager.ServiceInfoCallback
        callback = object : NsdManager.ServiceInfoCallback {
            override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {
                removeServiceInfoCallback(nsdManager, callback, unregister = false)
            }

            override fun onServiceUpdated(updated: NsdServiceInfo) {
                if (scanGeneration.get() != generation || isDisposed) {
                    removeServiceInfoCallback(nsdManager, callback, unregister = true)
                    return
                }
                val addresses = updated.hostAddresses
                val preferred = addresses.firstOrNull { it is Inet4Address }
                    ?: addresses.firstOrNull()
                val host = preferred?.hostAddress?.trim()
                val port = updated.port.takeIf { it > 0 }
                recordResolvedNsdService(updated, host, port, generation)
                if (!host.isNullOrEmpty()) {
                    removeServiceInfoCallback(nsdManager, callback, unregister = true)
                }
            }

            override fun onServiceLost() {}

            override fun onServiceInfoCallbackUnregistered() {
                synchronized(activeServiceInfoCallbacks) {
                    activeServiceInfoCallbacks.remove(callback)
                }
            }
        }

        synchronized(activeServiceInfoCallbacks) {
            if (scanGeneration.get() != generation || isDisposed) return
            activeServiceInfoCallbacks.add(callback)
        }
        try {
            nsdManager.registerServiceInfoCallback(serviceInfo, ioExecutor, callback)
        } catch (_: Exception) {
            removeServiceInfoCallback(nsdManager, callback, unregister = false)
        }
    }

    @RequiresApi(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    private fun removeServiceInfoCallback(
        nsdManager: NsdManager,
        callback: NsdManager.ServiceInfoCallback,
        unregister: Boolean
    ) {
        synchronized(activeServiceInfoCallbacks) {
            activeServiceInfoCallbacks.remove(callback)
        }
        if (unregister) {
            try {
                nsdManager.unregisterServiceInfoCallback(callback)
            } catch (_: Exception) {
            }
        }
    }

    private fun enqueueLegacyNsdResolve(
        nsdManager: NsdManager,
        serviceInfo: NsdServiceInfo,
        generation: Int
    ) {
        mainHandler.post {
            if (scanGeneration.get() != generation || isDisposed) return@post
            nsdResolveQueue.addLast(generation to serviceInfo)
            drainLegacyNsdResolveQueue(nsdManager)
        }
    }

    private fun drainLegacyNsdResolveQueue(nsdManager: NsdManager) {
        if (nsdResolveInFlight) return
        val currentGen = scanGeneration.get()
        while (nsdResolveQueue.isNotEmpty()) {
            val (gen, info) = nsdResolveQueue.removeFirst()
            if (gen != currentGen || isDisposed) continue
            nsdResolveInFlight = true
            try {
                @Suppress("DEPRECATION")
                nsdManager.resolveService(info, object : NsdManager.ResolveListener {
                    override fun onResolveFailed(serviceInfo: NsdServiceInfo?, errorCode: Int) {
                        mainHandler.post {
                            nsdResolveInFlight = false
                            drainLegacyNsdResolveQueue(nsdManager)
                        }
                    }

                    override fun onServiceResolved(resolved: NsdServiceInfo) {
                        if (scanGeneration.get() == gen && !isDisposed) {
                            @Suppress("DEPRECATION")
                            val host = resolved.host?.hostAddress?.trim()
                            val port = resolved.port.takeIf { it > 0 }
                            recordResolvedNsdService(resolved, host, port, gen)
                        }
                        mainHandler.post {
                            nsdResolveInFlight = false
                            drainLegacyNsdResolveQueue(nsdManager)
                        }
                    }
                })
                return
            } catch (_: Exception) {
                nsdResolveInFlight = false
            }
        }
    }

    private fun recordResolvedNsdService(
        resolved: NsdServiceInfo,
        host: String?,
        port: Int?,
        generation: Int
    ) {
        val rawName = resolved.serviceName?.trim().orEmpty()
        val normalizedType = normalizeMdnsServiceType(resolved.serviceType.orEmpty())
        val txt = linkedMapOf<String, String>()
        try {
            for ((k, v) in resolved.attributes) {
                if (k != null && v != null) {
                    val decoded = String(v, Charsets.UTF_8).trim()
                    if (decoded.isNotEmpty()) {
                        txt[k.trim()] = decoded
                    }
                }
            }
        } catch (_: Exception) {
        }

        val id = when {
            rawName.isNotEmpty() && normalizedType.isNotEmpty() ->
                "wifi:$normalizedType:${rawName.lowercase(Locale.ROOT)}"
            !host.isNullOrEmpty() && port != null -> "wifi:$host:$port"
            !host.isNullOrEmpty() -> "wifi:$host"
            else -> return
        }
        val displayName = rawName.ifBlank { host.orEmpty() }
        upsertDevice(
            generation = generation,
            id = id,
            transport = "wifi",
            displayName = displayName,
            host = host,
            port = port,
            serviceType = normalizedType.ifBlank { null },
            rssi = null,
            serviceUuids = emptyList(),
            manufacturerIds = emptyList(),
            txtRecords = txt
        )
    }

    private fun runBoundedSsdpSearch(wifiManager: WifiManager, generation: Int) {
        var lock: WifiManager.MulticastLock? = null
        var socket: DatagramSocket? = null
        try {
            lock = wifiManager.createMulticastLock("aegis_ssdp_scan").apply {
                setReferenceCounted(false)
                acquire()
            }
            activeMulticastLock = lock

            socket = DatagramSocket().apply {
                reuseAddress = true
                soTimeout = SSDP_SOCKET_TIMEOUT_MS
            }
            activeSsdpSocket = socket

            val probe = (
                "M-SEARCH * HTTP/1.1\r\n" +
                    "HOST: $SSDP_ADDRESS:$SSDP_PORT\r\n" +
                    "MAN: \"ssdp:discover\"\r\n" +
                    "MX: 2\r\n" +
                    "ST: ssdp:all\r\n\r\n"
                ).toByteArray(Charsets.UTF_8)
            val group = InetAddress.getByName(SSDP_ADDRESS)
            socket.send(DatagramPacket(probe, probe.size, group, SSDP_PORT))

            val deadline = SystemClock.elapsedRealtime() + SSDP_WINDOW_MS
            val buffer = ByteArray(4096)
            while (
                SystemClock.elapsedRealtime() < deadline &&
                scanGeneration.get() == generation &&
                !isDisposed &&
                !Thread.currentThread().isInterrupted
            ) {
                val response = DatagramPacket(buffer, buffer.size)
                try {
                    socket.receive(response)
                    val payload = String(response.data, 0, response.length, Charsets.UTF_8)
                    val sourceIp = response.address?.hostAddress.orEmpty()
                    val hit = parseSsdpResponse(payload, sourceIp)
                    if (hit != null && scanGeneration.get() == generation) {
                        upsertDevice(
                            generation = generation,
                            id = hit.id,
                            transport = "wifi",
                            displayName = hit.displayName,
                            host = hit.host,
                            port = hit.port,
                            serviceType = hit.serviceType,
                            rssi = null,
                            serviceUuids = emptyList(),
                            manufacturerIds = emptyList(),
                            txtRecords = hit.txtRecords
                        )
                    }
                } catch (_: SocketTimeoutException) {
                    // Continue receiving until the bounded SSDP window elapses.
                }
            }
        } catch (_: Exception) {
            // SSDP failure must never crash Wi-Fi mDNS or BLE scanning.
        } finally {
            try {
                socket?.close()
            } catch (_: Exception) {
            }
            if (activeSsdpSocket === socket) {
                activeSsdpSocket = null
            }
            try {
                if (lock != null && lock.isHeld) {
                    lock.release()
                }
            } catch (_: Exception) {
            }
            if (activeMulticastLock === lock) {
                activeMulticastLock = null
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun startBleDiscovery(generation: Int) {
        val hasBleFeature = activity.packageManager.hasSystemFeature(
            PackageManager.FEATURE_BLUETOOTH_LE
        )
        val btManager = activity.applicationContext.getSystemService(
            Context.BLUETOOTH_SERVICE
        ) as? BluetoothManager
        val adapter: BluetoothAdapter? = btManager?.adapter

        if (!hasBleFeature || adapter == null) {
            bluetoothState = "unavailable"
            bluetoothMessage = "Thiết bị không hỗ trợ Bluetooth LE."
            return
        }
        if (!hasBleScanPermission()) {
            bluetoothState = "permission_denied"
            bluetoothMessage = "Chưa cấp quyền quét Bluetooth lân cận."
            return
        }
        val btEnabled = try {
            adapter.isEnabled
        } catch (_: SecurityException) {
            bluetoothState = "permission_denied"
            bluetoothMessage = "Chưa cấp quyền Bluetooth."
            return
        }
        if (!btEnabled) {
            bluetoothState = "disabled"
            bluetoothMessage = "Bluetooth đang tắt."
            return
        }

        val scanner = try {
            adapter.bluetoothLeScanner
        } catch (_: SecurityException) {
            bluetoothState = "permission_denied"
            bluetoothMessage = "Chưa cấp quyền quét Bluetooth."
            return
        }
        if (scanner == null) {
            bluetoothState = "unavailable"
            bluetoothMessage = "Bộ quét Bluetooth LE không sẵn sàng."
            return
        }

        val callback = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult?) {
                if (result == null || scanGeneration.get() != generation || isDisposed) return
                handleBleScanResult(result, generation)
            }

            override fun onBatchScanResults(results: MutableList<ScanResult>?) {
                if (results == null || scanGeneration.get() != generation || isDisposed) return
                for (result in results) {
                    handleBleScanResult(result, generation)
                }
            }

            override fun onScanFailed(errorCode: Int) {
                if (scanGeneration.get() != generation || isDisposed) return
                mainHandler.post {
                    if (scanGeneration.get() == generation) {
                        bluetoothState = "error"
                        bluetoothMessage = "Lỗi quét Bluetooth LE (mã $errorCode)."
                        emitSnapshot(
                            isScanning = wifiState == "scanning",
                            isDone = wifiState != "scanning",
                            expectedGeneration = generation
                        )
                    }
                }
            }
        }

        try {
            val settings = ScanSettings.Builder()
                .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
                .build()
            scanner.startScan(null, settings, callback)
            activeBleScanner = scanner
            activeBleCallback = callback
            bluetoothState = "scanning"
            bluetoothMessage = ""
        } catch (_: SecurityException) {
            bluetoothState = "permission_denied"
            bluetoothMessage = "Chưa cấp quyền quét Bluetooth lân cận."
        } catch (e: Exception) {
            bluetoothState = "error"
            bluetoothMessage = e.message ?: "Không thể khởi động quét Bluetooth LE."
        }
    }

    @SuppressLint("MissingPermission")
    private fun handleBleScanResult(result: ScanResult, generation: Int) {
        val address = try {
            result.device?.address?.trim().orEmpty()
        } catch (_: SecurityException) {
            ""
        }
        if (address.isEmpty()) return

        val record = result.scanRecord
        val deviceName = if (hasBleConnectPermission()) {
            try {
                result.device?.name?.trim().orEmpty()
            } catch (_: SecurityException) {
                ""
            }
        } else {
            ""
        }
        val advName = record?.deviceName?.trim().orEmpty()
        val displayName = when {
            deviceName.isNotEmpty() -> deviceName
            advName.isNotEmpty() -> advName
            else -> address
        }

        val uuids = linkedSetOf<String>()
        record?.serviceUuids?.forEach { parcelUuid ->
            val normalized = normalizeBleUuid(parcelUuid.uuid.toString())
            if (normalized.isNotEmpty()) uuids.add(normalized)
        }
        record?.serviceData?.keys?.forEach { parcelUuid ->
            val normalized = normalizeBleUuid(parcelUuid.uuid.toString())
            if (normalized.isNotEmpty()) uuids.add(normalized)
        }

        val manufIds = linkedSetOf<Int>()
        val manufData = record?.manufacturerSpecificData
        if (manufData != null) {
            for (i in 0 until manufData.size()) {
                manufIds.add(manufData.keyAt(i))
            }
        }

        upsertDevice(
            generation = generation,
            id = "ble:${address.lowercase(Locale.ROOT)}",
            transport = "bluetooth",
            displayName = displayName,
            host = null,
            port = null,
            serviceType = null,
            rssi = result.rssi,
            serviceUuids = uuids.toList(),
            manufacturerIds = manufIds.toList(),
            txtRecords = emptyMap()
        )
    }

    private fun upsertDevice(
        generation: Int,
        id: String,
        transport: String,
        displayName: String,
        host: String?,
        port: Int?,
        serviceType: String?,
        rssi: Int?,
        serviceUuids: List<String>,
        manufacturerIds: List<Int>,
        txtRecords: Map<String, String>
    ) {
        synchronized(discoveredLock) {
            if (scanGeneration.get() != generation || isDisposed) return
            val existing = discoveredDevices[id]
            if (existing == null) {
                discoveredDevices[id] = linkedMapOf(
                    "id" to id,
                    "transport" to transport,
                    "display_name" to displayName,
                    "host" to host,
                    "port" to port,
                    "service_type" to serviceType,
                    "rssi" to rssi,
                    "service_uuids" to serviceUuids.sorted(),
                    "manufacturer_ids" to manufacturerIds.sorted(),
                    "txt_records" to txtRecords
                )
            } else {
                val prevName = (existing["display_name"] as? String).orEmpty()
                if (prevName.isBlank() || (displayName.length > prevName.length && !displayName.equals(host, ignoreCase = true))) {
                    existing["display_name"] = displayName
                }
                if (!host.isNullOrBlank()) {
                    existing["host"] = host
                }
                if (port != null) {
                    existing["port"] = port
                }
                if (!serviceType.isNullOrBlank() && (existing["service_type"] as? String).isNullOrBlank()) {
                    existing["service_type"] = serviceType
                }
                val prevRssi = existing["rssi"] as? Int
                if (rssi != null && (prevRssi == null || rssi > prevRssi)) {
                    existing["rssi"] = rssi
                }
                @Suppress("UNCHECKED_CAST")
                val prevUuids = (existing["service_uuids"] as? List<String>).orEmpty()
                existing["service_uuids"] = (prevUuids + serviceUuids).distinct().sorted()
                @Suppress("UNCHECKED_CAST")
                val prevManufs = (existing["manufacturer_ids"] as? List<Int>).orEmpty()
                existing["manufacturer_ids"] = (prevManufs + manufacturerIds).distinct().sorted()
                @Suppress("UNCHECKED_CAST")
                val prevTxt = (existing["txt_records"] as? Map<String, String>).orEmpty()
                existing["txt_records"] = prevTxt + txtRecords
            }

            if (!emitScheduled) {
                emitScheduled = true
                val task = Runnable {
                    val stillActive = synchronized(discoveredLock) {
                        emitScheduled = false
                        scanGeneration.get() == generation && !isDisposed
                    }
                    if (stillActive) {
                        emitSnapshot(
                            isScanning = true,
                            isDone = false,
                            expectedGeneration = generation
                        )
                    }
                }
                emitThrottleRunnable = task
                mainHandler.postDelayed(task, EMIT_THROTTLE_MS)
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun stopScanInternal(emitDone: Boolean) {
        val wasActive = wifiState == "scanning" || bluetoothState == "scanning"
        waitingForPermissions = false
        pendingDurationMs = 0L
        synchronized(discoveredLock) {
            scanGeneration.incrementAndGet()
            emitScheduled = false
        }

        stopTimerRunnable?.let { mainHandler.removeCallbacks(it) }
        stopTimerRunnable = null
        emitThrottleRunnable?.let { mainHandler.removeCallbacks(it) }
        emitThrottleRunnable = null

        val bleScanner = activeBleScanner
        val bleCallback = activeBleCallback
        activeBleScanner = null
        activeBleCallback = null
        if (bleScanner != null && bleCallback != null) {
            try {
                bleScanner.stopScan(bleCallback)
            } catch (_: SecurityException) {
            } catch (_: IllegalStateException) {
            } catch (_: Exception) {
            }
        }

        val nsdManager = activity.applicationContext.getSystemService(
            Context.NSD_SERVICE
        ) as? NsdManager
        if (nsdManager != null) {
            val listenersSnapshot = activeNsdListeners.toList()
            activeNsdListeners.clear()
            for (listener in listenersSnapshot) {
                try {
                    nsdManager.stopServiceDiscovery(listener)
                } catch (_: Exception) {
                }
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                val callbacksSnapshot = synchronized(activeServiceInfoCallbacks) {
                    val copy = activeServiceInfoCallbacks.toList()
                    activeServiceInfoCallbacks.clear()
                    copy
                }
                for (cb in callbacksSnapshot) {
                    try {
                        nsdManager.unregisterServiceInfoCallback(
                            cb as NsdManager.ServiceInfoCallback
                        )
                    } catch (_: Exception) {
                    }
                }
            }
        } else {
            activeNsdListeners.clear()
            synchronized(activeServiceInfoCallbacks) {
                activeServiceInfoCallbacks.clear()
            }
        }
        nsdResolveQueue.clear()
        nsdResolveInFlight = false

        try {
            activeSsdpSocket?.close()
        } catch (_: Exception) {
        }
        activeSsdpSocket = null
        activeSsdpFuture?.cancel(true)
        activeSsdpFuture = null
        val lock = activeMulticastLock
        activeMulticastLock = null
        try {
            if (lock != null && lock.isHeld) {
                lock.release()
            }
        } catch (_: Exception) {
        }

        if (wifiState == "scanning") {
            wifiState = "ready"
        }
        if (bluetoothState == "scanning") {
            bluetoothState = "ready"
        }

        if (emitDone && wasActive && !isDisposed) {
            emitSnapshot(isScanning = false, isDone = true)
        }
    }

    private fun emitSnapshot(
        isScanning: Boolean,
        isDone: Boolean,
        expectedGeneration: Int? = null
    ) {
        if (expectedGeneration != null && (scanGeneration.get() != expectedGeneration || isDisposed)) {
            return
        }
        val sink = eventSink ?: return
        val devicesCopy = synchronized(discoveredLock) {
            if (expectedGeneration != null && (scanGeneration.get() != expectedGeneration || isDisposed)) {
                return
            }
            discoveredDevices.values.map { entry ->
                HashMap<String, Any?>(entry)
            }
        }
        val elapsed = if (scanStartedAtMs > 0L) {
            (SystemClock.elapsedRealtime() - scanStartedAtMs).coerceIn(0L, activeDurationMs)
        } else {
            0L
        }
        val payload = mapOf(
            "is_scanning" to isScanning,
            "is_done" to isDone,
            "elapsed_ms" to elapsed,
            "duration_ms" to activeDurationMs,
            "radio_status" to mapOf(
                "wifi_state" to wifiState,
                "bluetooth_state" to bluetoothState,
                "wifi_message" to wifiMessage,
                "bluetooth_message" to bluetoothMessage
            ),
            "devices" to devicesCopy
        )
        mainHandler.post {
            if (expectedGeneration != null && (scanGeneration.get() != expectedGeneration || isDisposed)) {
                return@post
            }
            try {
                sink.success(payload)
            } catch (_: Exception) {
                // Ignore if Flutter EventChannel detached during teardown.
            }
        }
    }
}
