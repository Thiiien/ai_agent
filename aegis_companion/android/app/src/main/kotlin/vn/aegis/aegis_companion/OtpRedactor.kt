package vn.aegis.aegis_companion

import java.util.regex.Pattern

object OtpRedactor {
    const val REDACTED_TOKEN = "[REDACTED-OTP]"

    // Android ICU rejects inline UNICODE_CHARACTER_CLASS flags; CASE_INSENSITIVE is Unicode-aware on Android and UNICODE_CASE matches on JVM.
    private const val REGEX_FLAGS = Pattern.CASE_INSENSITIVE or Pattern.UNICODE_CASE

    private val otpAfterKeywordRegex = Pattern.compile(
        """((?:^|[^\p{L}\p{N}])(?:mã\s*(?:xác\s*(?:thực|nhận|minh)|otp|bảo\s*mật|đăng\s*nhập|kích\s*hoạt)|ma\s*(?:xac\s*(?:thuc|nhan|minh)|otp|bao\s*mat|dang\s*nhap|kich\s*hoat)|otp(?:\s*code)?|verification\s*code|verify\s*code|security\s*code|auth(?:entication)?\s*code|login\s*code|one[-\s]?time\s*(?:password|code)|passcode|2fa\s*code|pin(?:\s*code)?)[^\p{N}\n]{0,36})(?<!\d)\d{4,8}(?!\d)""",
        REGEX_FLAGS
    ).toRegex()

    private val otpBeforeKeywordRegex = Pattern.compile(
        """(?<!\d)\d{4,8}(?!\d)([^\p{N}\n]{0,28}(?:is\s+your\s+(?:[\p{L}\s]{0,16}\s+)?(?:otp|verification\s+code|security\s+code|login\s+code|passcode|code)|là\s+mã\s+(?:otp|xác\s*(?:thực|nhận|minh)|bảo\s*mật|đăng\s*nhập|kích\s*hoạt)|la\s+ma\s+(?:otp|xac\s*(?:thuc|nhan|minh)|bao\s*mat|dang\s*nhap|kich\s*hoat)|\((?:otp|mã\s*xác\s*thực|ma\s*xac\s*thuc)\)))(?=$|[^\p{L}\p{N}])""",
        REGEX_FLAGS
    ).toRegex()

    fun redact(raw: String?): String {
        if (raw.isNullOrEmpty()) return ""
        val pass1 = otpAfterKeywordRegex.replace(raw) { match ->
            "${match.groupValues[1]}$REDACTED_TOKEN"
        }
        return otpBeforeKeywordRegex.replace(pass1) { match ->
            "$REDACTED_TOKEN${match.groupValues[1]}"
        }
    }
}
