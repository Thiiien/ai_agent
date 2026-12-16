import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:flutter/material.dart';

class ApprovalRequestCard extends StatelessWidget {
  const ApprovalRequestCard({
    super.key,
    required this.approval,
    required this.controller,
  });

  final ApprovalRequestInfo approval;
  final CompanionController controller;

  String _formatArguments(Map<String, Object?> arguments) {
    final List<String> parts = <String>[];
    for (final MapEntry<String, Object?> entry in arguments.entries) {
      if (entry.key == 'taint_source') {
        continue;
      }
      parts.add('${entry.key}: ${entry.value}');
    }
    return parts.join(', ');
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final String? decidedStatus = controller.approvalDecisionStatus(
      approval.approvalId,
    );
    final bool isPending =
        decidedStatus == null && approval.status == 'pending';
    final bool isBusy = controller.isDecidingApproval(approval.approvalId);
    final String? notice = controller.approvalNotice(approval.approvalId);
    final String targetLabel = controller.resolveApprovalTargetLabel(approval);
    final String formattedArgs = _formatArguments(approval.arguments);
    final bool isHighRisk =
        approval.riskTier.toLowerCase() == 'high' || approval.hasTaintWarning;
    final Color accentColor = isHighRisk ? semantic.danger : semantic.warning;
    final Color badgeBg = isHighRisk
        ? semantic.dangerContainer
        : semantic.warningContainer;
    final Color badgeFg = isHighRisk
        ? semantic.onDangerContainer
        : semantic.onWarningContainer;

    return Card(
      key: Key('approval_card_${approval.approvalId}'),
      margin: const EdgeInsets.only(bottom: AegisSpacing.md),
      color: scheme.surfaceContainer,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.md),
        side: BorderSide(
          color: accentColor.withValues(alpha: 0.65),
          width: 1.5,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: <Widget>[
                Container(
                  width: 34,
                  height: 34,
                  decoration: BoxDecoration(
                    color: badgeBg,
                    borderRadius: BorderRadius.circular(AegisRadius.sm),
                  ),
                  child: Icon(
                    Icons.verified_user_outlined,
                    size: 19,
                    color: badgeFg,
                  ),
                ),
                const SizedBox(width: AegisSpacing.md),
                Expanded(
                  child: Text(
                    'Phê duyệt Bảo mật (${approval.riskTier.toUpperCase()})',
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
                AegisStatusPill(
                  label: approval.riskTier.toUpperCase(),
                  icon: Icons.gpp_maybe_outlined,
                  backgroundColor: badgeBg,
                  foregroundColor: badgeFg,
                ),
              ],
            ),
            if (approval.hasTaintWarning) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              Container(
                key: Key('approval_taint_warning_${approval.approvalId}'),
                width: double.infinity,
                padding: const EdgeInsets.all(AegisSpacing.md),
                decoration: BoxDecoration(
                  color: semantic.dangerContainer,
                  borderRadius: BorderRadius.circular(AegisRadius.sm),
                  border: Border.all(
                    color: semantic.danger.withValues(alpha: 0.4),
                  ),
                ),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Icon(
                      Icons.gpp_maybe_outlined,
                      size: 18,
                      color: semantic.onDangerContainer,
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(
                      child: Text(
                        'Cảnh báo Taint Lock — Nguồn dữ liệu không tin cậy '
                        '(${approval.effectiveTaintSource}): Lệnh này phát sinh '
                        'sau khi đọc dữ liệu bên ngoài. Hãy kiểm tra kỹ tham số!',
                        style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: semantic.onDangerContainer,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ],
            const SizedBox(height: AegisSpacing.md),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(AegisSpacing.md),
              decoration: BoxDecoration(
                color: scheme.surfaceContainerLow,
                borderRadius: BorderRadius.circular(AegisRadius.sm),
                border: Border.all(color: semantic.cardBorder),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    'Hành động: ${approval.toolName}',
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  if (targetLabel.isNotEmpty) ...<Widget>[
                    const SizedBox(height: AegisSpacing.xs),
                    Text(
                      'Đối tượng đích: $targetLabel',
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ],
                  if (formattedArgs.isNotEmpty) ...<Widget>[
                    const SizedBox(height: AegisSpacing.xs),
                    Text(
                      'Tham số: $formattedArgs',
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ],
                  if (approval.expiresAt.isNotEmpty) ...<Widget>[
                    const SizedBox(height: AegisSpacing.xs),
                    Text(
                      'Thời hạn hiệu lực: ${approval.expiresAt}',
                      style: Theme.of(context).textTheme.labelSmall,
                    ),
                  ],
                ],
              ),
            ),
            if (notice != null && notice.isNotEmpty) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              Container(
                key: Key('approval_biometric_notice_${approval.approvalId}'),
                width: double.infinity,
                padding: const EdgeInsets.all(AegisSpacing.sm + 2),
                decoration: BoxDecoration(
                  color: semantic.dangerContainer,
                  borderRadius: BorderRadius.circular(AegisRadius.sm),
                ),
                child: Text(
                  notice,
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: semantic.onDangerContainer,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
            ],
            const SizedBox(height: AegisSpacing.md),
            if (isPending)
              Row(
                children: <Widget>[
                  Expanded(
                    child: OutlinedButton.icon(
                      key: Key('approval_reject_${approval.approvalId}'),
                      onPressed: isBusy
                          ? null
                          : () => unawaited(controller.rejectRequest(approval)),
                      icon: const Icon(Icons.close_rounded, size: 18),
                      label: const Text('Từ chối'),
                    ),
                  ),
                  const SizedBox(width: AegisSpacing.sm),
                  Expanded(
                    child: FilledButton.icon(
                      key: Key('approval_approve_${approval.approvalId}'),
                      onPressed: isBusy
                          ? null
                          : () =>
                                unawaited(controller.approveRequest(approval)),
                      icon: isBusy
                          ? const SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                              ),
                            )
                          : const Icon(Icons.fingerprint_rounded, size: 18),
                      label: const Text('Chấp thuận'),
                    ),
                  ),
                ],
              )
            else
              AegisStatusPill(
                label: (decidedStatus ?? approval.status) == 'approved'
                    ? 'Trạng thái: Đã chấp thuận (xác thực chủ máy)'
                    : 'Trạng thái: Đã từ chối an toàn',
                icon: (decidedStatus ?? approval.status) == 'approved'
                    ? Icons.check_circle_outline_rounded
                    : Icons.block_rounded,
                backgroundColor:
                    (decidedStatus ?? approval.status) == 'approved'
                    ? semantic.successContainer
                    : scheme.surfaceContainerLow,
                foregroundColor:
                    (decidedStatus ?? approval.status) == 'approved'
                    ? semantic.onSuccessContainer
                    : semantic.mutedText,
              ),
          ],
        ),
      ),
    );
  }
}
