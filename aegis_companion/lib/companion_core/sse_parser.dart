import 'dart:async';
import 'dart:convert';

import 'package:aegis_companion/companion_core/models.dart';

Stream<ChatStreamEvent> parseSseByteStream(Stream<List<int>> byteStream) {
  final Stream<String> lines = byteStream
      .transform(utf8.decoder)
      .transform(const LineSplitter());
  return parseSseLines(lines);
}

Stream<ChatStreamEvent> parseSseLines(Stream<String> lines) async* {
  String currentEvent = 'message';
  final List<String> dataLines = <String>[];

  ChatStreamEvent? decodeFrame(String eventName, String rawData) {
    if (rawData.trim().isEmpty) {
      return null;
    }
    final Object? decoded;
    try {
      decoded = jsonDecode(rawData);
    } on FormatException {
      if (eventName == 'token') {
        return ChatTokenEvent(rawData);
      }
      return ChatErrorEvent('Dữ liệu SSE không hợp lệ: $rawData');
    }

    if (decoded is! Map<String, dynamic>) {
      return null;
    }

    switch (eventName) {
      case 'token':
        return ChatTokenEvent((decoded['text'] as String?) ?? '');
      case 'tool_call':
        return ChatToolCallEvent(ToolCallInfo.fromJson(decoded));
      case 'approval_required':
        return ChatApprovalRequiredEvent(ApprovalRequestInfo.fromJson(decoded));
      case 'done':
        final Object? rawTools = decoded['tool_calls'];
        final List<ToolCallInfo> tools = rawTools is List<dynamic>
            ? rawTools
                  .whereType<Map<String, dynamic>>()
                  .map(ToolCallInfo.fromJson)
                  .toList()
            : const <ToolCallInfo>[];
        final Object? rawCitations = decoded['citations'];
        final List<CitationInfo> citations = rawCitations is List<dynamic>
            ? rawCitations
                  .whereType<Map<String, dynamic>>()
                  .map(CitationInfo.fromJson)
                  .toList()
            : const <CitationInfo>[];
        return ChatDoneEvent(
          sessionId: (decoded['session_id'] as String?) ?? '',
          status: (decoded['status'] as String?) ?? 'completed',
          executionMode: (decoded['execution_mode'] as String?) ?? 'fast',
          toolCalls: tools,
          citations: citations,
        );
      case 'error':
        return ChatErrorEvent(
          (decoded['message'] as String?) ??
              (decoded['detail'] as String?) ??
              'Lỗi từ Assistant Core.',
        );
      default:
        return null;
    }
  }

  await for (final String line in lines) {
    if (line.isEmpty) {
      if (dataLines.isNotEmpty) {
        final String joined = dataLines.join('\n');
        final ChatStreamEvent? parsed = decodeFrame(currentEvent, joined);
        dataLines.clear();
        currentEvent = 'message';
        if (parsed != null) {
          yield parsed;
        }
      } else {
        currentEvent = 'message';
      }
      continue;
    }
    if (line.startsWith(':')) {
      continue;
    }
    if (line.startsWith('event:')) {
      currentEvent = line.substring('event:'.length).trim();
      continue;
    }
    if (line.startsWith('data:')) {
      String value = line.substring('data:'.length);
      if (value.startsWith(' ')) {
        value = value.substring(1);
      }
      dataLines.add(value);
    }
  }

  if (dataLines.isNotEmpty) {
    final ChatStreamEvent? tail = decodeFrame(
      currentEvent,
      dataLines.join('\n'),
    );
    if (tail != null) {
      yield tail;
    }
  }
}
