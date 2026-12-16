const String redactedOtpToken = '[REDACTED-OTP]';

final RegExp _otpAfterKeywordPattern = RegExp(
  r'((?:^|[^\p{L}\p{N}])(?:mã\s*(?:xác\s*(?:thực|nhận|minh)|otp|bảo\s*mật|đăng\s*nhập|kích\s*hoạt)|ma\s*(?:xac\s*(?:thuc|nhan|minh)|otp|bao\s*mat|dang\s*nhap|kich\s*hoat)|otp(?:\s*code)?|verification\s*code|verify\s*code|security\s*code|auth(?:entication)?\s*code|login\s*code|one[-\s]?time\s*(?:password|code)|passcode|2fa\s*code|pin(?:\s*code)?)[^\p{N}\n]{0,36})(?<!\d)\d{4,8}(?!\d)',
  caseSensitive: false,
  unicode: true,
);

final RegExp _otpBeforeKeywordPattern = RegExp(
  r'(?<!\d)\d{4,8}(?!\d)([^\p{N}\n]{0,28}(?:is\s+your\s+(?:[\p{L}\s]{0,16}\s+)?(?:otp|verification\s+code|security\s+code|login\s+code|passcode|code)|là\s+mã\s+(?:otp|xác\s*(?:thực|nhận|minh)|bảo\s*mật|đăng\s*nhập|kích\s*hoạt)|la\s+ma\s+(?:otp|xac\s*(?:thuc|nhan|minh)|bao\s*mat|dang\s*nhap|kich\s*hoat)|\((?:otp|mã\s*xác\s*thực|ma\s*xac\s*thuc)\)))(?=$|[^\p{L}\p{N}])',
  caseSensitive: false,
  unicode: true,
);

String redactOtpCodes(String text) {
  if (text.isEmpty) {
    return text;
  }
  final String pass1 = text.replaceAllMapped(
    _otpAfterKeywordPattern,
    (Match m) => '${m.group(1)}$redactedOtpToken',
  );
  return pass1.replaceAllMapped(
    _otpBeforeKeywordPattern,
    (Match m) => '$redactedOtpToken${m.group(1)}',
  );
}

Object? _scrubValue(Object? value) {
  if (value is String) {
    return redactOtpCodes(value);
  }
  if (value is List<Object?>) {
    return value.map(_scrubValue).toList();
  }
  if (value is Map<Object?, Object?>) {
    return <String, Object?>{
      for (final MapEntry<Object?, Object?> entry in value.entries)
        if (entry.key is String) entry.key as String: _scrubValue(entry.value),
    };
  }
  return value;
}

Map<String, Object?> redactNotificationsPayload(Map<String, Object?> payload) {
  final Object? scrubbed = _scrubValue(payload);
  if (scrubbed is Map<String, Object?>) {
    return scrubbed;
  }
  return const <String, Object?>{};
}

final RegExp _nonDigitPattern = RegExp(r'\D+');
final RegExp _unicodeLetterPattern = RegExp(r'\p{L}', unicode: true);

String _normalizeVnPhoneDigits(String digits) {
  if (digits.startsWith('84') && digits.length >= 3) {
    return '0${digits.substring(2)}';
  }
  return digits;
}

bool _matchesContactPhone(
  Object? rawPhones,
  String needle,
  String queryDigits,
) {
  if (rawPhones is! List<Object?>) {
    return false;
  }
  final String normalizedQuery = _normalizeVnPhoneDigits(queryDigits);
  for (final Object? rawPhone in rawPhones) {
    if (rawPhone is! String) {
      continue;
    }
    if (rawPhone.toLowerCase().contains(needle)) {
      return true;
    }
    if (queryDigits.isNotEmpty) {
      final String phoneDigits = rawPhone.replaceAll(_nonDigitPattern, '');
      if (phoneDigits.contains(queryDigits) ||
          _normalizeVnPhoneDigits(phoneDigits).startsWith(normalizedQuery)) {
        return true;
      }
    }
  }
  return false;
}

Map<String, Object?> filterContactsSearchPayload(
  Map<String, Object?> payload, {
  required String query,
  int limit = 5,
}) {
  final String needle = query.trim().toLowerCase();
  if (needle.isEmpty) {
    return const <String, Object?>{
      'contacts': <Map<String, Object?>>[],
      'count': 0,
    };
  }
  final String queryDigits = _unicodeLetterPattern.hasMatch(needle)
      ? ''
      : needle.replaceAll(_nonDigitPattern, '');
  final int safeLimit = limit.clamp(1, 20);
  final Object? rawContacts = payload['contacts'];
  if (rawContacts is! List<Object?>) {
    return const <String, Object?>{
      'contacts': <Map<String, Object?>>[],
      'count': 0,
    };
  }

  final List<Map<String, Object?>> matched = <Map<String, Object?>>[];
  for (final Object? item in rawContacts) {
    if (item is! Map<Object?, Object?>) {
      continue;
    }
    final Map<String, Object?> normalized = <String, Object?>{
      for (final MapEntry<Object?, Object?> e in item.entries)
        if (e.key is String) e.key as String: e.value,
    };
    final String displayName =
        ((normalized['display_name'] as String?) ??
                (normalized['name'] as String?) ??
                '')
            .toLowerCase();
    if (displayName.contains(needle) ||
        _matchesContactPhone(normalized['phones'], needle, queryDigits)) {
      matched.add(normalized);
      if (matched.length >= safeLimit) {
        break;
      }
    }
  }

  return <String, Object?>{
    ...payload,
    'contacts': matched,
    'count': matched.length,
  };
}
