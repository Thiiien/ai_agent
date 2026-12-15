package vn.aegis.aegis_companion

object OtpRedactor {
    const val REDACTED_TOKEN = "[REDACTED-OTP]"

    private val otpAfterKeywordRegex = Regex(
        """(?Ui)((?:^|[^\p{L}\p{N}])(?:mã\s*(?:xác\s*(?:thực|nhận|minh)|otp|bảo\s*mật|đăng\s*nhập|kích\s*hoạt)|ma\s*(?:xac\s*(?:thuc|nhan|minh)|otp|bao\s*mat)|otp(?:\s*code)?|verification\s*code|verify\s*code|security\s*code|auth(?:entication)?\s*code|login\s*code|one[-\s]?time\s*(?:password|code)|passcode|2fa\s*code|pin(?:\s*code)?)[^\p{N}\n]{0,36})(?<!\d)\d{4,8}(?!\d)"""
    )

    private val otpBeforeKeywordRegex = Regex(
        """(?Ui)(?<!\d)\d{4,8}(?!\d)([^\p{N}\n]{0,28}(?:is\s+your\s+(?:[\p{L}\s]{0,16}\s+)?(?:otp|verification\s+code|security\s+code|login\s+code|passcode|code)|là\s+mã\s+(?:otp|xác\s*(?:thực|nhận|minh)|bảo\s*mật|đăng\s*nhập)|\((?:otp|mã\s*xác\s*thực)\)))(?=$|[^\p{L}\p{N}])"""
    )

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
