package vn.aegis.aegis_companion

import org.junit.Assert.assertEquals
import org.junit.Test

class OtpRedactorTest {
    @Test
    fun redactsVietnameseAccentedOtpsCaseInsensitively() {
        assertEquals(
            "Mã xác thực giao dịch: [REDACTED-OTP]. Không chia sẻ.",
            OtpRedactor.redact("Mã xác thực giao dịch: 482910. Không chia sẻ.")
        )
        assertEquals(
            "MÃ XÁC NHẬN: [REDACTED-OTP]",
            OtpRedactor.redact("MÃ XÁC NHẬN: 839201")
        )
        assertEquals(
            "[REDACTED-OTP] là mã bảo mật của bạn",
            OtpRedactor.redact("654321 là mã bảo mật của bạn")
        )
        assertEquals(
            "Mã đăng nhập Aegis là [REDACTED-OTP]",
            OtpRedactor.redact("Mã đăng nhập Aegis là 9912")
        )
        assertEquals(
            "Mã kích hoạt: [REDACTED-OTP]",
            OtpRedactor.redact("Mã kích hoạt: 12345678")
        )
    }

    @Test
    fun redactsVietnameseUnaccentedOtpsBeforeAndAfterKeyword() {
        assertEquals(
            "Ma xac thuc cua ban la [REDACTED-OTP]",
            OtpRedactor.redact("Ma xac thuc cua ban la 482910")
        )
        assertEquals(
            "MA DANG NHAP: [REDACTED-OTP]",
            OtpRedactor.redact("MA DANG NHAP: 778899")
        )
        assertEquals(
            "[REDACTED-OTP] la ma xac thuc cua ban",
            OtpRedactor.redact("112233 la ma xac thuc cua ban")
        )
        assertEquals(
            "[REDACTED-OTP] (ma xac thuc)",
            OtpRedactor.redact("445566 (ma xac thuc)")
        )
    }

    @Test
    fun redactsEnglishOtpsBeforeAndAfterKeyword() {
        assertEquals(
            "Your verification code is [REDACTED-OTP]",
            OtpRedactor.redact("Your verification code is 991204")
        )
        assertEquals(
            "OTP code: [REDACTED-OTP]",
            OtpRedactor.redact("OTP code: 123456")
        )
        assertEquals(
            "[REDACTED-OTP] is your Google verification code.",
            OtpRedactor.redact("739201 is your Google verification code.")
        )
        assertEquals(
            "One-time password: [REDACTED-OTP]",
            OtpRedactor.redact("One-time password: 314159")
        )
    }

    @Test
    fun preservesNonOtpNumbersAndEmptyInputs() {
        assertEquals("", OtpRedactor.redact(null))
        assertEquals("", OtpRedactor.redact(""))
        assertEquals(
            "Đơn hàng #20260412 đã giao lúc 14:30",
            OtpRedactor.redact("Đơn hàng #20260412 đã giao lúc 14:30")
        )
        assertEquals(
            "Gọi hotline 0901234567 để được hỗ trợ",
            OtpRedactor.redact("Gọi hotline 0901234567 để được hỗ trợ")
        )
    }
}
