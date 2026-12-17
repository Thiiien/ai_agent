package vn.aegis.aegis_companion

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.location.Address
import android.location.Geocoder
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.atomic.AtomicBoolean

class DeviceLocationProvider(private val activity: Activity) {
    internal data class LocationSample(
        val provider: String,
        val latitude: Double,
        val longitude: Double,
        val timeMs: Long
    )

    companion object {
        const val METHOD_CHANNEL = "vn.aegis.companion/location"
        const val REQ_COARSE_LOCATION = 4401
        const val MAX_LAST_KNOWN_AGE_MS = 15L * 60L * 1000L
        const val FIX_TIMEOUT_MS = 6_000L
        const val GEOCODER_TIMEOUT_MS = 2_000L

        internal fun isValidCoordinates(latitude: Double, longitude: Double): Boolean {
            return latitude.isFinite() &&
                longitude.isFinite() &&
                latitude in -90.0..90.0 &&
                longitude in -180.0..180.0
        }

        internal fun isFreshLocation(
            fixTimeMs: Long,
            nowMs: Long,
            maxAgeMs: Long = MAX_LAST_KNOWN_AGE_MS
        ): Boolean {
            if (fixTimeMs <= 0L) return false
            val ageMs = nowMs - fixTimeMs
            return ageMs <= maxAgeMs && ageMs >= -60_000L
        }

        internal fun selectNewestFreshSample(
            samples: List<LocationSample>,
            nowMs: Long,
            maxAgeMs: Long = MAX_LAST_KNOWN_AGE_MS
        ): LocationSample? {
            return samples
                .asSequence()
                .filter { sample ->
                    isValidCoordinates(sample.latitude, sample.longitude) &&
                        isFreshLocation(sample.timeMs, nowMs, maxAgeMs)
                }
                .maxByOrNull { it.timeMs }
        }

        internal fun extractLocalityName(
            locality: String?,
            subAdminArea: String?,
            adminArea: String?
        ): String? {
            for (candidate in listOf(locality, subAdminArea, adminArea)) {
                val clean = candidate?.trim()
                if (!clean.isNullOrEmpty()) {
                    return clean
                }
            }
            return null
        }

        internal fun candidateProviders(sdkInt: Int, hasFineLocation: Boolean): List<String> {
            return buildList {
                if (sdkInt >= Build.VERSION_CODES.S) {
                    add(LocationManager.FUSED_PROVIDER)
                }
                add(LocationManager.NETWORK_PROVIDER)
                if (sdkInt >= Build.VERSION_CODES.S || hasFineLocation) {
                    add(LocationManager.GPS_PROVIDER)
                }
            }
        }

        internal fun buildPayload(
            status: String,
            latitude: Double? = null,
            longitude: Double? = null,
            localityName: String? = null
        ): Map<String, Any?> {
            if (status != "ok") {
                return mapOf("status" to status)
            }
            if (latitude == null || longitude == null || !isValidCoordinates(latitude, longitude)) {
                return mapOf("status" to "unavailable")
            }
            val cleanLocality = localityName?.trim()?.takeIf { it.isNotEmpty() }
            val payload = linkedMapOf<String, Any?>(
                "status" to "ok",
                "latitude" to latitude,
                "longitude" to longitude
            )
            if (cleanLocality != null) {
                payload["locality_name"] = cleanLocality
            }
            return payload
        }
    }

    private class ActiveRequest(val result: MethodChannel.Result) {
        val completed = AtomicBoolean(false)
        var waitingForPermission: Boolean = false
        var locationManager: LocationManager? = null
        var cancellationSignal: CancellationSignal? = null
        var locationListener: LocationListener? = null
        var fixTimeoutRunnable: Runnable? = null
        var geocoderTimeoutRunnable: Runnable? = null
        var geocoderFuture: Future<*>? = null
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val geocoderExecutor: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "aegis-location-geocoder").apply { isDaemon = true }
    }

    @Volatile
    private var isDisposed = false
    private var activeRequest: ActiveRequest? = null

    fun handleMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getCurrentLocation" -> {
                @Suppress("UNCHECKED_CAST")
                val args = call.arguments as? Map<String, Any?>
                val requestPermission = (args?.get("requestPermission") as? Boolean) ?: false
                getCurrentLocation(requestPermission, result)
            }
            else -> result.notImplemented()
        }
    }

    fun getCurrentLocation(requestPermission: Boolean, result: MethodChannel.Result) {
        if (isDisposed) {
            safeReply(result, buildPayload("unavailable"))
            return
        }

        cancelActiveRequest()

        if (!hasCoarseOrFineLocationPermission()) {
            if (!requestPermission) {
                safeReply(result, buildPayload("permission_denied"))
                return
            }
            val request = ActiveRequest(result).apply { waitingForPermission = true }
            activeRequest = request
            try {
                ActivityCompat.requestPermissions(
                    activity,
                    arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION),
                    REQ_COARSE_LOCATION
                )
            } catch (_: Exception) {
                completeRequest(request, buildPayload("unavailable"))
            }
            return
        }

        val request = ActiveRequest(result)
        activeRequest = request
        fetchCoarseLocation(request)
    }

    fun onRequestPermissionsResult(requestCode: Int): Boolean {
        if (requestCode != REQ_COARSE_LOCATION) {
            return false
        }
        val request = activeRequest
        if (request == null || !request.waitingForPermission) {
            return false
        }
        request.waitingForPermission = false
        if (isDisposed) {
            completeRequest(request, buildPayload("unavailable"))
            return true
        }
        if (!hasCoarseOrFineLocationPermission()) {
            completeRequest(request, buildPayload("permission_denied"))
            return true
        }
        fetchCoarseLocation(request)
        return true
    }

    fun dispose() {
        isDisposed = true
        cancelActiveRequest()
        geocoderExecutor.shutdownNow()
    }

    private fun hasFineLocationPermission(): Boolean {
        return ContextCompat.checkSelfPermission(
            activity,
            Manifest.permission.ACCESS_FINE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED
    }

    private fun hasCoarseOrFineLocationPermission(): Boolean {
        return ContextCompat.checkSelfPermission(
            activity,
            Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED || hasFineLocationPermission()
    }

    @SuppressLint("MissingPermission")
    private fun fetchCoarseLocation(request: ActiveRequest) {
        if (isDisposed || request.completed.get()) return

        val locationManager = activity.applicationContext.getSystemService(
            Context.LOCATION_SERVICE
        ) as? LocationManager
        if (locationManager == null) {
            completeRequest(request, buildPayload("unavailable"))
            return
        }
        request.locationManager = locationManager

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val locationEnabled = try {
                locationManager.isLocationEnabled
            } catch (_: Exception) {
                true
            }
            if (!locationEnabled) {
                completeRequest(request, buildPayload("service_disabled"))
                return
            }
        }

        val candidateProviders = candidateProviders(
            sdkInt = Build.VERSION.SDK_INT,
            hasFineLocation = hasFineLocationPermission()
        )

        val enabledProviders = candidateProviders.filter { provider ->
            try {
                locationManager.isProviderEnabled(provider)
            } catch (_: Exception) {
                false
            }
        }
        if (enabledProviders.isEmpty()) {
            completeRequest(request, buildPayload("service_disabled"))
            return
        }

        val lastKnownSamples = mutableListOf<LocationSample>()
        var sawSecurityException = false
        for (provider in enabledProviders) {
            try {
                val loc = locationManager.getLastKnownLocation(provider)
                if (loc != null) {
                    lastKnownSamples.add(
                        LocationSample(
                            provider = provider,
                            latitude = loc.latitude,
                            longitude = loc.longitude,
                            timeMs = loc.time
                        )
                    )
                }
            } catch (_: SecurityException) {
                sawSecurityException = true
            } catch (_: Exception) {
            }
        }

        val fresh = selectNewestFreshSample(lastKnownSamples, System.currentTimeMillis())
        if (fresh != null) {
            resolveLocalityAndComplete(request, fresh.latitude, fresh.longitude)
            return
        }

        if (sawSecurityException && !hasCoarseOrFineLocationPermission()) {
            completeRequest(request, buildPayload("permission_denied"))
            return
        }

        requestSingleFix(request, locationManager, enabledProviders.first())
    }

    @SuppressLint("MissingPermission")
    private fun requestSingleFix(
        request: ActiveRequest,
        locationManager: LocationManager,
        provider: String
    ) {
        val timeoutTask = Runnable {
            completeRequest(request, buildPayload("unavailable"))
        }
        request.fixTimeoutRunnable = timeoutTask
        mainHandler.postDelayed(timeoutTask, FIX_TIMEOUT_MS)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val signal = CancellationSignal()
            request.cancellationSignal = signal
            try {
                locationManager.getCurrentLocation(
                    provider,
                    signal,
                    ContextCompat.getMainExecutor(activity)
                ) { location: Location? ->
                    if (isDisposed || request.completed.get()) return@getCurrentLocation
                    releaseLocationFixResources(request)
                    if (location != null && isValidCoordinates(location.latitude, location.longitude)) {
                        resolveLocalityAndComplete(request, location.latitude, location.longitude)
                    } else {
                        completeRequest(request, buildPayload("unavailable"))
                    }
                }
            } catch (_: SecurityException) {
                completeRequest(request, buildPayload("permission_denied"))
            } catch (_: Exception) {
                completeRequest(request, buildPayload("unavailable"))
            }
            return
        }

        val listener = object : LocationListener {
            override fun onLocationChanged(location: Location) {
                if (isDisposed || request.completed.get()) return
                releaseLocationFixResources(request)
                if (isValidCoordinates(location.latitude, location.longitude)) {
                    resolveLocalityAndComplete(request, location.latitude, location.longitude)
                } else {
                    completeRequest(request, buildPayload("unavailable"))
                }
            }

            override fun onProviderDisabled(disabledProvider: String) {
                if (isDisposed || request.completed.get()) return
                completeRequest(request, buildPayload("service_disabled"))
            }

            override fun onProviderEnabled(enabledProvider: String) {}

            @Deprecated("Deprecated in Android API 29")
            override fun onStatusChanged(providerName: String?, status: Int, extras: Bundle?) {}
        }
        request.locationListener = listener
        try {
            @Suppress("DEPRECATION")
            locationManager.requestSingleUpdate(provider, listener, Looper.getMainLooper())
        } catch (_: SecurityException) {
            completeRequest(request, buildPayload("permission_denied"))
        } catch (_: Exception) {
            completeRequest(request, buildPayload("unavailable"))
        }
    }

    private fun resolveLocalityAndComplete(
        request: ActiveRequest,
        latitude: Double,
        longitude: Double
    ) {
        releaseLocationFixResources(request)
        if (isDisposed || request.completed.get()) return

        if (!Geocoder.isPresent()) {
            completeRequest(request, buildPayload("ok", latitude, longitude, null))
            return
        }

        val geocoderTimeout = Runnable {
            completeRequest(request, buildPayload("ok", latitude, longitude, null))
        }
        request.geocoderTimeoutRunnable = geocoderTimeout
        mainHandler.postDelayed(geocoderTimeout, GEOCODER_TIMEOUT_MS)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            try {
                val geocoder = Geocoder(activity.applicationContext, Locale.getDefault())
                geocoder.getFromLocation(
                    latitude,
                    longitude,
                    1,
                    object : Geocoder.GeocodeListener {
                        override fun onGeocode(addresses: MutableList<Address>) {
                            val first = addresses.firstOrNull()
                            val locality = if (first != null) {
                                extractLocalityName(
                                    first.locality,
                                    first.subAdminArea,
                                    first.adminArea
                                )
                            } else {
                                null
                            }
                            completeRequest(
                                request,
                                buildPayload("ok", latitude, longitude, locality)
                            )
                        }

                        override fun onError(errorMessage: String?) {
                            completeRequest(
                                request,
                                buildPayload("ok", latitude, longitude, null)
                            )
                        }
                    }
                )
            } catch (_: Exception) {
                completeRequest(request, buildPayload("ok", latitude, longitude, null))
            }
            return
        }

        try {
            request.geocoderFuture = geocoderExecutor.submit {
                val locality = try {
                    val geocoder = Geocoder(activity.applicationContext, Locale.getDefault())
                    @Suppress("DEPRECATION")
                    val addresses = geocoder.getFromLocation(latitude, longitude, 1)
                    val first = addresses?.firstOrNull()
                    if (first != null) {
                        extractLocalityName(
                            first.locality,
                            first.subAdminArea,
                            first.adminArea
                        )
                    } else {
                        null
                    }
                } catch (_: Exception) {
                    null
                }
                completeRequest(request, buildPayload("ok", latitude, longitude, locality))
            }
        } catch (_: Exception) {
            completeRequest(request, buildPayload("ok", latitude, longitude, null))
        }
    }

    private fun releaseLocationFixResources(request: ActiveRequest) {
        request.fixTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
        request.fixTimeoutRunnable = null

        val signal = request.cancellationSignal
        request.cancellationSignal = null
        if (signal != null) {
            try {
                signal.cancel()
            } catch (_: Exception) {
            }
        }

        val listener = request.locationListener
        request.locationListener = null
        if (listener != null) {
            try {
                request.locationManager?.removeUpdates(listener)
            } catch (_: Exception) {
            }
        }
    }

    private fun releaseAllRequestResources(request: ActiveRequest) {
        releaseLocationFixResources(request)
        request.geocoderTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
        request.geocoderTimeoutRunnable = null
        request.geocoderFuture?.cancel(true)
        request.geocoderFuture = null
        request.locationManager = null
    }

    private fun cancelActiveRequest() {
        val previous = activeRequest
        activeRequest = null
        if (previous != null) {
            completeRequest(previous, buildPayload("unavailable"))
        }
    }

    private fun completeRequest(request: ActiveRequest, payload: Map<String, Any?>) {
        if (!request.completed.compareAndSet(false, true)) {
            return
        }
        val finishOnMain = Runnable {
            releaseAllRequestResources(request)
            if (activeRequest === request) {
                activeRequest = null
            }
            safeReply(request.result, payload)
        }
        if (Looper.myLooper() == Looper.getMainLooper()) {
            finishOnMain.run()
        } else {
            mainHandler.post(finishOnMain)
        }
    }

    private fun safeReply(result: MethodChannel.Result, payload: Map<String, Any?>) {
        try {
            result.success(payload)
        } catch (_: Exception) {
            // Ignore if Flutter engine already detached during activity teardown.
        }
    }
}
