package vn.aegis.aegis_companion

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class NearbyDeviceScannerTest {
    @Test
    fun clampDurationBoundsScanWindow() {
        assertEquals(9_000L, NearbyDeviceScanner.clampDurationMs(null))
        assertEquals(3_000L, NearbyDeviceScanner.clampDurationMs(500L))
        assertEquals(8_500L, NearbyDeviceScanner.clampDurationMs(8_500L))
        assertEquals(15_000L, NearbyDeviceScanner.clampDurationMs(60_000L))
    }

    @Test
    fun normalizeBleUuidExtractsStandard16BitShortForm() {
        assertEquals(
            "fcd2",
            NearbyDeviceScanner.normalizeBleUuid("0000FCD2-0000-1000-8000-00805F9B34FB")
        )
        assertEquals(
            "fff6",
            NearbyDeviceScanner.normalizeBleUuid("0xFFF6")
        )
        assertEquals(
            "cba20d00-224d-11e6-9fb8-0002a5d5c51b",
            NearbyDeviceScanner.normalizeBleUuid("CBA20D00-224D-11E6-9FB8-0002A5D5C51B")
        )
    }

    @Test
    fun parseSsdpResponseExtractsHostPortServiceTypeAndMetadata() {
        val packet = (
            "HTTP/1.1 200 OK\r\n" +
                "CACHE-CONTROL: max-age=100\r\n" +
                "LOCATION: http://192.168.1.25:8080/description.xml\r\n" +
                "SERVER: Linux/3.14.0 UPnP/1.0 IpBridge/1.26.0\r\n" +
                "ST: urn:schemas-upnp-org:device:Basic:1\r\n" +
                "USN: uuid:2f402f80-da50-11e1-9b23-001788123456\r\n\r\n"
            )

        val hit = NearbyDeviceScanner.parseSsdpResponse(packet, "192.168.1.25")
        assertNotNull(hit)
        assertEquals("wifi:ssdp:192.168.1.25:8080", hit!!.id)
        assertEquals("192.168.1.25", hit.host)
        assertEquals(8080, hit.port)
        assertEquals("IpBridge/1.26.0", hit.displayName)
        assertEquals("ssdp:urn:schemas-upnp-org:device:basic:1", hit.serviceType)
        assertEquals("http://192.168.1.25:8080/description.xml", hit.txtRecords["location"])
    }

    @Test
    fun parseSsdpResponseIgnoresEmptyPacket() {
        assertNull(NearbyDeviceScanner.parseSsdpResponse("", ""))
    }
}
