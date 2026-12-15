import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter/material.dart';

class AssistantChatView extends StatefulWidget {
  const AssistantChatView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  State<AssistantChatView> createState() => _AssistantChatViewState();
}

class _AssistantChatViewState extends State<AssistantChatView> {
  final TextEditingController _inputController = TextEditingController();

  @override
  void dispose() {
    _inputController.dispose();
    super.dispose();
  }

  void _submitText() {
    final String text = _inputController.text.trim();
    if (text.isEmpty || widget.controller.isStreamingChat) {
      return;
    }
    _inputController.clear();
    unawaited(widget.controller.sendChatMessage(text));
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final List<ChatMessage> messages = controller.messages;
    final String headerTitle = controller.activeSessionTitle.isEmpty
        ? 'Phiên hội thoại mới'
        : controller.activeSessionTitle;
    final String localeBadge = controller.voiceLocale == VoicePort.localeViVn
        ? 'VI (vi-VN)'
        : 'EN (en-US)';

    return Column(
      children: <Widget>[
        Material(
          color: Theme.of(context).colorScheme.surfaceContainerLow,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    headerTitle,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.titleSmall,
                  ),
                ),
                TextButton.icon(
                  key: const Key('voice_locale_toggle'),
                  onPressed: controller.toggleVoiceLocale,
                  icon: const Icon(Icons.language, size: 18),
                  label: Text(localeBadge),
                ),
                TextButton.icon(
                  key: const Key('new_session_button'),
                  onPressed: controller.startNewSession,
                  icon: const Icon(Icons.add_comment_outlined, size: 18),
                  label: const Text('Phiên mới'),
                ),
              ],
            ),
          ),
        ),
        if (controller.voiceNotice != null)
          Container(
            key: const Key('voice_permission_banner'),
            width: double.infinity,
            color: Theme.of(context).colorScheme.errorContainer,
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Text(
              controller.voiceNotice!,
              style: TextStyle(
                color: Theme.of(context).colorScheme.onErrorContainer,
              ),
            ),
          ),
        if (controller.isVoiceListening)
          Container(
            key: const Key('voice_listening_banner'),
            width: double.infinity,
            color: Theme.of(context).colorScheme.secondaryContainer,
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
            child: Row(
              children: <Widget>[
                const Icon(Icons.graphic_eq, size: 18),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    controller.partialTranscript.isEmpty
                        ? 'Đang nghe giọng nói (${controller.voiceLocale})...'
                        : 'Đang nghe: ${controller.partialTranscript}',
                  ),
                ),
              ],
            ),
          ),
        Expanded(
          child: messages.isEmpty
              ? const Center(
                  child: Padding(
                    padding: EdgeInsets.all(24),
                    child: Text(
                      'Xin chào! Tôi là Aegis — Trợ lý Cá nhân của bạn. Hãy nhập hoặc nói yêu cầu.',
                      textAlign: TextAlign.center,
                    ),
                  ),
                )
              : ListView.builder(
                  padding: const EdgeInsets.all(16),
                  itemCount: messages.length,
                  itemBuilder: (BuildContext context, int index) {
                    final ChatMessage msg = messages[index];
                    return _ChatMessageTile(
                      message: msg,
                      onSpeak: msg.role == 'assistant' && msg.text.isNotEmpty
                          ? () => controller.speakText(msg.text)
                          : null,
                    );
                  },
                ),
        ),
        SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
            child: Row(
              children: <Widget>[
                IconButton.filledTonal(
                  key: const Key('voice_mic_button'),
                  onPressed: controller.toggleVoiceListening,
                  icon: Icon(
                    controller.isVoiceListening ? Icons.stop : Icons.mic,
                  ),
                  tooltip: controller.isVoiceListening
                      ? 'Dừng nghe'
                      : 'Nói yêu cầu',
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: TextField(
                    key: const Key('chat_input_field'),
                    controller: _inputController,
                    onSubmitted: (_) => _submitText(),
                    decoration: const InputDecoration(
                      hintText: 'Nhập tin nhắn cho Aegis...',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                IconButton.filled(
                  key: const Key('chat_send_button'),
                  onPressed: controller.isStreamingChat ? null : _submitText,
                  icon: const Icon(Icons.send),
                  tooltip: 'Gửi',
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

class _ChatMessageTile extends StatelessWidget {
  const _ChatMessageTile({
    required this.message,
    this.onSpeak,
  });

  final ChatMessage message;
  final VoidCallback? onSpeak;

  @override
  Widget build(BuildContext context) {
    final bool isUser = message.role == 'user';
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final Color bubbleColor = isUser
        ? scheme.primaryContainer
        : (message.isError
              ? scheme.errorContainer
              : scheme.surfaceContainerHighest);

    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.all(12),
        constraints: const BoxConstraints(maxWidth: 520),
        decoration: BoxDecoration(
          color: bubbleColor,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            if (message.toolCalls.isNotEmpty) ...<Widget>[
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: message.toolCalls
                    .map(
                      (ToolCallInfo tool) => Chip(
                        visualDensity: VisualDensity.compact,
                        avatar: const Icon(Icons.build_outlined, size: 14),
                        label: Text(
                          '${tool.toolName} (${tool.riskTier.toUpperCase()})',
                          style: Theme.of(context).textTheme.labelSmall,
                        ),
                      ),
                    )
                    .toList(),
              ),
              const SizedBox(height: 6),
            ],
            if (message.text.isNotEmpty)
              Text(message.text)
            else if (message.isStreaming)
              const Text('Đang phản hồi...'),
            if (message.approvalRequest != null) ...<Widget>[
              const SizedBox(height: 8),
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: scheme.tertiaryContainer,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  'Chờ phê duyệt (${message.approvalRequest!.riskTier.toUpperCase()}): '
                  '${message.approvalRequest!.toolName}',
                ),
              ),
            ],
            if (message.citations.isNotEmpty) ...<Widget>[
              const SizedBox(height: 8),
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: message.citations
                    .map(
                      (CitationInfo cit) => Chip(
                        visualDensity: VisualDensity.compact,
                        avatar: const Icon(
                          Icons.description_outlined,
                          size: 14,
                        ),
                        label: Text(
                          'Nguồn: ${cit.source}',
                          style: Theme.of(context).textTheme.labelSmall,
                        ),
                      ),
                    )
                    .toList(),
              ),
            ],
            if (onSpeak != null && !message.isStreaming) ...<Widget>[
              const SizedBox(height: 4),
              Align(
                alignment: Alignment.centerRight,
                child: IconButton(
                  key: Key('speak_message_${message.id}'),
                  visualDensity: VisualDensity.compact,
                  iconSize: 18,
                  onPressed: onSpeak,
                  icon: const Icon(Icons.volume_up_outlined),
                  tooltip: 'Đọc phản hồi',
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
