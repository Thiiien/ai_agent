package vn.aegis.aegis_companion

import android.location.LocationManager
import android.os.Build
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DeviceLocationProviderTest {
    @Test
    fun isValidCoordinatesValidatesFiniteGeographicBounds() {
        assertTrue(DeviceLocationProvider.isValidCoordinates(21.0285, 105.8542))
        assertTrue(DeviceLocationProvider.isValidCoordinates(-90.0, 180.0))
        assertTrue(DeviceLocationProvider.isValidCoordinates(90.0, -180.0))

        assertFalse(DeviceLocationProvider.isValidCoordinates(Double.NaN, 105.0))
        assertFalse(DeviceLocationProvider.isValidCoordinates(21.0, Double.POSITIVE_INFINITY))
        assertFalse(DeviceLocationProvider.isValidCoordinates(90.1, 105.0))
        assertFalse(DeviceLocationProvider.isValidCoordinates(-90.1, 105.0))
        assertFalse(DeviceLocationProvider.isValidCoordinates(21.0, 180.1))
        assertFalse(DeviceLocationProvider.isValidCoordinates(21.0, -180.1))
    }

    @Test
    fun selectNewestFreshSamplePicksNewestValidFixWithinFifteenMinutes() {
        val nowMs = 1_700_000_000_000L
        val samples = listOf(
            DeviceLocationProvider.LocationSample(
                provider = "gps",
                latitude = 21.01,
                longitude = 105.81,
                timeMs = nowMs - 20L * 60L * 1000L // stale (20 min)
            ),
            DeviceLocationProvider.LocationSample(
                provider = "network",
                latitude = 21.02,
                longitude = 105.82,
                timeMs = nowMs - 5L * 60L * 1000L // fresh (5 min)
            ),
            DeviceLocationProvider.LocationSample(
                provider = "fused",
                latitude = 21.03,
                longitude = 105.83,
                timeMs = nowMs - 2L * 60L * 1000L // freshest (2 min)
            ),
            DeviceLocationProvider.LocationSample(
                provider = "bad",
                latitude = 999.0,
                longitude = 105.84,
                timeMs = nowMs - 1_000L // invalid coordinates
            )
        )

        val picked = DeviceLocationProvider.selectNewestFreshSample(samples, nowMs)
        assertNotNull(picked)
        assertEquals("fused", picked!!.provider)
        assertEquals(21.03, picked.latitude, 0.0001)
        assertEquals(105.83, picked.longitude, 0.0001)
    }

    @Test
    fun selectNewestFreshSampleReturnsNullWhenAllSamplesStaleOrInvalid() {
        val nowMs = 1_700_000_000_000L
        val samples = listOf(
            DeviceLocationProvider.LocationSample(
                provider = "network",
                latitude = 21.02,
                longitude = 105.82,
                timeMs = nowMs - (DeviceLocationProvider.MAX_LAST_KNOWN_AGE_MS + 1_000L)
            ),
            DeviceLocationProvider.LocationSample(
                provider = "gps",
                latitude = 21.02,
                longitude = 105.82,
                timeMs = 0L
            )
        )

        assertNull(DeviceLocationProvider.selectNewestFreshSample(samples, nowMs))
    }

    @Test
    fun extractLocalityNameFollowsPriorityAndTrims() {
        assertEquals(
            "Hà Nội",
            DeviceLocationProvider.extractLocalityName("  Hà Nội ", "Hoàn Kiếm", "Hà Nội")
        )
        assertEquals(
            "Quận 1",
            DeviceLocationProvider.extractLocalityName("   ", " Quận 1 ", "TP. Hồ Chí Minh")
        )
        assertEquals(
            "Đà Nẵng",
            DeviceLocationProvider.extractLocalityName(null, "", " Đà Nẵng ")
        )
        assertNull(DeviceLocationProvider.extractLocalityName(null, "  ", null))
    }

    @Test
    fun buildPayloadValidatesOkCoordinatesAndPreservesErrorStatuses() {
        val ok = DeviceLocationProvider.buildPayload(
            status = "ok",
            latitude = 21.0285,
            longitude = 105.8542,
            localityName = " Hà Nội "
        )
        assertEquals("ok", ok["status"])
        assertEquals(21.0285, ok["latitude"])
        assertEquals(105.8542, ok["longitude"])
        assertEquals("Hà Nội", ok["locality_name"])

        val invalidOk = DeviceLocationProvider.buildPayload(
            status = "ok",
            latitude = Double.NaN,
            longitude = 105.8542,
            localityName = "Hà Nội"
        )
        assertEquals("unavailable", invalidOk["status"])
        assertNull(invalidOk["latitude"])

        val denied = DeviceLocationProvider.buildPayload("permission_denied")
        assertEquals(mapOf("status" to "permission_denied"), denied)
    }

    @Test
    fun candidateProvidersExcludesGpsForCoarseOnlyOnApi30AndBelow() {
        assertEquals(
            listOf(LocationManager.NETWORK_PROVIDER),
            DeviceLocationProvider.candidateProviders(
                sdkInt = Build.VERSION_CODES.R,
                hasFineLocation = false
            )
        )
        assertEquals(
            listOf(LocationManager.NETWORK_PROVIDER, LocationManager.GPS_PROVIDER),
            DeviceLocationProvider.candidateProviders(
                sdkInt = Build.VERSION_CODES.R,
                hasFineLocation = true
            )
        )
        assertEquals(
            listOf(
                LocationManager.FUSED_PROVIDER,
                LocationManager.NETWORK_PROVIDER,
                LocationManager.GPS_PROVIDER
            ),
            DeviceLocationProvider.candidateProviders(
                sdkInt = Build.VERSION_CODES.S,
                hasFineLocation = false
            )
        )
    }
}
