import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/approval_request_card.dart';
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
  final ScrollController _scrollController = ScrollController();
  int _lastMessageCount = 0;
  int _lastMessageTextLength = 0;

  static const List<({IconData icon, String label, String prompt})>
  _starterPrompts = <({IconData icon, String label, String prompt})>[
    (
      icon: Icons.alarm_add_outlined,
      label: 'Đặt báo thức 7h sáng',
      prompt: 'Đặt báo thức 7 giờ sáng mai',
    ),
    (
      icon: Icons.checklist_outlined,
      label: 'Kiểm tra công việc',
      prompt: 'Tôi đang có những công việc nào cần làm?',
    ),
    (
      icon: Icons.devices_other_outlined,
      label: 'Xem trạng thái thiết bị',
      prompt: 'Kiểm tra danh sách thiết bị đang kết nối giúp tôi',
    ),
  ];

  @override
  void dispose() {
    _inputController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _scheduleScrollToBottomIfNeeded(List<ChatMessage> messages) {
    final int count = messages.length;
    final int tailLen = count > 0 ? messages.last.text.length : 0;
    if (count == _lastMessageCount && tailLen == _lastMessageTextLength) {
      return;
    }
    _lastMessageCount = count;
    _lastMessageTextLength = tailLen;
    if (count == 0) {
      return;
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_scrollController.hasClients) {
        return;
      }
      final double target = _scrollController.position.maxScrollExtent;
      final bool reduceMotion = MediaQuery.disableAnimationsOf(context);
      if (reduceMotion) {
        _scrollController.jumpTo(target);
      } else {
        _scrollController.animateTo(
          target,
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOutCubic,
        );
      }
    });
  }

  void _submitText([String? overrideText]) {
    final String text = (overrideText ?? _inputController.text).trim();
    if (text.isEmpty || widget.controller.isStreamingChat) {
      return;
    }
    if (overrideText == null) {
      _inputController.clear();
    }
    unawaited(widget.controller.sendChatMessage(text));
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final List<ChatMessage> messages = controller.messages;
    _scheduleScrollToBottomIfNeeded(messages);

    final String headerTitle = controller.activeSessionTitle.isEmpty
        ? 'Phiên hội thoại mới'
        : controller.activeSessionTitle;
    final String localeBadge = controller.voiceLocale == VoicePort.localeViVn
        ? 'VI (vi-VN)'
        : 'EN (en-US)';

    final Widget sessionBar = Container(
      decoration: BoxDecoration(
        color: scheme.surfaceContainerLow,
        border: Border(
          bottom: BorderSide(color: semantic.cardBorder, width: 1),
        ),
      ),
      padding: const EdgeInsets.symmetric(
        horizontal: AegisSpacing.lg,
        vertical: AegisSpacing.xs,
      ),
      child: AegisResponsiveBody(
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
            const SizedBox(width: AegisSpacing.xs),
            TextButton.icon(
              key: const Key('voice_locale_toggle'),
              onPressed: controller.toggleVoiceLocale,
              style: TextButton.styleFrom(
                padding: const EdgeInsets.symmetric(
                  horizontal: AegisSpacing.sm,
                  vertical: AegisSpacing.xs,
                ),
                textStyle: Theme.of(context).textTheme.labelSmall?.copyWith(
                  fontWeight: FontWeight.w600,
                ),
              ),
              icon: const Icon(Icons.language_rounded, size: 15),
              label: Text(localeBadge),
            ),
            TextButton.icon(
              key: const Key('new_session_button'),
              onPressed: controller.startNewSession,
              style: TextButton.styleFrom(
                padding: const EdgeInsets.symmetric(
                  horizontal: AegisSpacing.sm,
                  vertical: AegisSpacing.xs,
                ),
                textStyle: Theme.of(context).textTheme.labelSmall?.copyWith(
                  fontWeight: FontWeight.w600,
                ),
              ),
              icon: const Icon(Icons.add_comment_outlined, size: 15),
              label: const Text('Phiên mới'),
            ),
          ],
        ),
      ),
    );

    final Widget? voiceNoticeBanner = controller.voiceNotice == null
        ? null
        : Container(
            key: const Key('voice_permission_banner'),
            width: double.infinity,
            color: semantic.dangerContainer,
            padding: const EdgeInsets.symmetric(
              horizontal: AegisSpacing.lg,
              vertical: AegisSpacing.sm,
            ),
            child: Row(
              children: <Widget>[
                Icon(
                  Icons.mic_off_outlined,
                  size: 18,
                  color: semantic.onDangerContainer,
                ),
                const SizedBox(width: AegisSpacing.sm),
                Expanded(
                  child: Text(
                    controller.voiceNotice!,
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                      color: semantic.onDangerContainer,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
              ],
            ),
          );

    final Widget? voiceListeningBanner = !controller.isVoiceListening
        ? null
        : Container(
            key: const Key('voice_listening_banner'),
            width: double.infinity,
            decoration: BoxDecoration(
              color: scheme.secondaryContainer,
              border: Border(
                bottom: BorderSide(
                  color: scheme.secondary.withValues(alpha: 0.35),
                ),
              ),
            ),
            padding: const EdgeInsets.symmetric(
              horizontal: AegisSpacing.lg,
              vertical: AegisSpacing.md,
            ),
            child: Row(
              children: <Widget>[
                Icon(
                  Icons.graphic_eq_rounded,
                  size: 20,
                  color: scheme.onSecondaryContainer,
                ),
                const SizedBox(width: AegisSpacing.sm),
                Expanded(
                  child: Text(
                    controller.partialTranscript.isEmpty
                        ? 'Đang nghe giọng nói (${controller.voiceLocale})...'
                        : 'Đang nghe: ${controller.partialTranscript}',
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      color: scheme.onSecondaryContainer,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
              ],
            ),
          );

    final Widget composerBar = Container(
      decoration: BoxDecoration(
        color: scheme.surfaceContainer,
        border: Border(top: BorderSide(color: semantic.cardBorder, width: 1)),
      ),
      child: SafeArea(
        top: false,
        child: AegisResponsiveBody(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(
              AegisSpacing.md,
              AegisSpacing.sm,
              AegisSpacing.md,
              AegisSpacing.md,
            ),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: <Widget>[
                IconButton.filledTonal(
                  key: const Key('voice_mic_button'),
                  onPressed: controller.toggleVoiceListening,
                  style: controller.isVoiceListening
                      ? IconButton.styleFrom(
                          backgroundColor: semantic.dangerContainer,
                          foregroundColor: semantic.onDangerContainer,
                        )
                      : null,
                  icon: Icon(
                    controller.isVoiceListening
                        ? Icons.stop_rounded
                        : Icons.mic_none_rounded,
                  ),
                  tooltip: controller.isVoiceListening
                      ? 'Dừng nghe'
                      : 'Nói yêu cầu',
                ),
                const SizedBox(width: AegisSpacing.sm),
                Expanded(
                  child: TextField(
                    key: const Key('chat_input_field'),
                    controller: _inputController,
                    minLines: 1,
                    maxLines: 4,
                    textInputAction: TextInputAction.send,
                    onSubmitted: (_) => _submitText(),
                    decoration: InputDecoration(
                      hintText: 'Nhập tin nhắn cho Aegis...',
                      hintMaxLines: 1,
                      isDense: true,
                      contentPadding: const EdgeInsets.symmetric(
                        horizontal: AegisSpacing.lg,
                        vertical: AegisSpacing.md,
                      ),
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(24),
                        borderSide: BorderSide(color: semantic.cardBorder),
                      ),
                      enabledBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(24),
                        borderSide: BorderSide(color: semantic.cardBorder),
                      ),
                      focusedBorder: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(24),
                        borderSide: BorderSide(
                          color: scheme.primary,
                          width: 1.6,
                        ),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: AegisSpacing.sm),
                IconButton.filled(
                  key: const Key('chat_send_button'),
                  onPressed: controller.isStreamingChat ? null : _submitText,
                  icon: controller.isStreamingChat
                      ? const SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.arrow_upward_rounded),
                  tooltip: 'Gửi',
                ),
              ],
            ),
          ),
        ),
      ),
    );

    final double minNormalHeight =
        160 +
        (voiceNoticeBanner != null ? 52 : 0) +
        (voiceListeningBanner != null ? 60 : 0);

    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        if (constraints.maxHeight < minNormalHeight) {
          return SingleChildScrollView(
            reverse: true,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                sessionBar,
                if (voiceNoticeBanner != null) voiceNoticeBanner,
                if (voiceListeningBanner != null) voiceListeningBanner,
                composerBar,
              ],
            ),
          );
        }
        return Column(
          children: <Widget>[
            sessionBar,
            if (voiceNoticeBanner != null) voiceNoticeBanner,
            if (voiceListeningBanner != null) voiceListeningBanner,
            Expanded(
              child: messages.isEmpty
                  ? _ChatEmptyState(
                      onSelectPrompt: controller.isStreamingChat
                          ? null
                          : _submitText,
                      prompts: _starterPrompts,
                    )
                  : AegisResponsiveBody(
                      child: ListView.builder(
                        controller: _scrollController,
                        padding: const EdgeInsets.fromLTRB(
                          AegisSpacing.lg,
                          AegisSpacing.lg,
                          AegisSpacing.lg,
                          AegisSpacing.md,
                        ),
                        itemCount: messages.length,
                        itemBuilder: (BuildContext context, int index) {
                          final ChatMessage msg = messages[index];
                          return _ChatMessageTile(
                            message: msg,
                            controller: controller,
                            onSpeak:
                                msg.role == 'assistant' && msg.text.isNotEmpty
                                ? () => controller.speakText(msg.text)
                                : null,
                          );
                        },
                      ),
                    ),
            ),
            composerBar,
          ],
        );
      },
    );
  }
}

class _ChatEmptyState extends StatelessWidget {
  const _ChatEmptyState({
    required this.prompts,
    required this.onSelectPrompt,
  });

  final List<({IconData icon, String label, String prompt})> prompts;
  final void Function(String prompt)? onSelectPrompt;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(AegisSpacing.xl),
        child: AegisResponsiveBody(
          maxWidth: 460,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Container(
                width: 60,
                height: 60,
                decoration: BoxDecoration(
                  color: scheme.primaryContainer,
                  borderRadius: BorderRadius.circular(AegisRadius.lg),
                ),
                child: Icon(
                  Icons.shield_outlined,
                  size: 32,
                  color: scheme.onPrimaryContainer,
                ),
              ),
              const SizedBox(height: AegisSpacing.lg),
              Text(
                'Xin chào! Tôi là Aegis — Trợ lý Cá nhân của bạn. Hãy nhập hoặc nói yêu cầu.',
                textAlign: TextAlign.center,
                style: Theme.of(context).textTheme.bodyLarge?.copyWith(
                  color: semantic.mutedText,
                ),
              ),
              const SizedBox(height: AegisSpacing.xl),
              Wrap(
                spacing: AegisSpacing.sm,
                runSpacing: AegisSpacing.sm,
                alignment: WrapAlignment.center,
                children: prompts
                    .map(
                      (p) => ActionChip(
                        avatar: Icon(p.icon, size: 16, color: scheme.primary),
                        label: Text(p.label),
                        onPressed: onSelectPrompt == null
                            ? null
                            : () => onSelectPrompt!(p.prompt),
                      ),
                    )
                    .toList(growable: false),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ChatMessageTile extends StatelessWidget {
  const _ChatMessageTile({
    required this.message,
    required this.controller,
    this.onSpeak,
  });

  final ChatMessage message;
  final CompanionController controller;
  final VoidCallback? onSpeak;

  @override
  Widget build(BuildContext context) {
    final bool isUser = message.role == 'user';
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final Color bubbleColor = isUser
        ? semantic.userBubble
        : (message.isError
              ? semantic.dangerContainer
              : semantic.assistantBubble);
    final Color textColor = isUser
        ? semantic.onUserBubble
        : (message.isError
              ? semantic.onDangerContainer
              : semantic.onAssistantBubble);

    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.only(bottom: AegisSpacing.md),
        padding: const EdgeInsets.symmetric(
          horizontal: AegisSpacing.lg,
          vertical: AegisSpacing.md,
        ),
        constraints: const BoxConstraints(maxWidth: 540),
        decoration: BoxDecoration(
          color: bubbleColor,
          borderRadius: BorderRadius.only(
            topLeft: const Radius.circular(AegisRadius.lg),
            topRight: const Radius.circular(AegisRadius.lg),
            bottomLeft: Radius.circular(isUser ? AegisRadius.lg : 6),
            bottomRight: Radius.circular(isUser ? 6 : AegisRadius.lg),
          ),
          border: isUser
              ? null
              : Border.all(
                  color: message.isError
                      ? semantic.danger.withValues(alpha: 0.4)
                      : semantic.cardBorder,
                ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            if (message.toolCalls.isNotEmpty) ...<Widget>[
              Wrap(
                spacing: AegisSpacing.xs + 2,
                runSpacing: AegisSpacing.xs + 2,
                children: message.toolCalls
                    .map(
                      (ToolCallInfo tool) {
                        final bool isHigh =
                            tool.riskTier.toLowerCase() == 'high';
                        return AegisStatusPill(
                          icon: Icons.build_outlined,
                          label:
                              '${tool.toolName} (${tool.riskTier.toUpperCase()})',
                          backgroundColor: isHigh
                              ? semantic.dangerContainer
                              : scheme.surfaceContainerLow,
                          foregroundColor: isHigh
                              ? semantic.onDangerContainer
                              : semantic.mutedText,
                        );
                      },
                    )
                    .toList(growable: false),
              ),
              const SizedBox(height: AegisSpacing.sm),
            ],
            if (message.text.isNotEmpty)
              Text(
                message.text,
                style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                  color: textColor,
                ),
              )
            else if (message.isStreaming)
              Row(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  if (!MediaQuery.disableAnimationsOf(context)) ...<Widget>[
                    SizedBox(
                      width: 14,
                      height: 14,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: scheme.primary,
                      ),
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                  ],
                  Text(
                    'Đang phản hồi...',
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      color: semantic.mutedText,
                    ),
                  ),
                ],
              ),
            if (message.approvalRequest != null) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              ApprovalRequestCard(
                approval: message.approvalRequest!,
                controller: controller,
              ),
            ],
            if (message.citations.isNotEmpty) ...<Widget>[
              const SizedBox(height: AegisSpacing.sm),
              Wrap(
                spacing: AegisSpacing.xs + 2,
                runSpacing: AegisSpacing.xs + 2,
                children: message.citations
                    .map(
                      (CitationInfo cit) => AegisStatusPill(
                        icon: Icons.description_outlined,
                        label: 'Nguồn: ${cit.source}',
                        backgroundColor: scheme.surfaceContainerLow,
                        foregroundColor: scheme.onSurface,
                      ),
                    )
                    .toList(growable: false),
              ),
            ],
            if (onSpeak != null && !message.isStreaming) ...<Widget>[
              const SizedBox(height: AegisSpacing.xs),
              Align(
                alignment: Alignment.centerRight,
                child: IconButton(
                  key: Key('speak_message_${message.id}'),
                  iconSize: 20,
                  onPressed: onSpeak,
                  icon: Icon(
                    Icons.volume_up_outlined,
                    color: semantic.mutedText,
                  ),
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
