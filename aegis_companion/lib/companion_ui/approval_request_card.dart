import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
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
    final String? decidedStatus = controller.approvalDecisionStatus(
      approval.approvalId,
    );
    final bool isPending =
        decidedStatus == null && approval.status == 'pending';
    final bool isBusy = controller.isDecidingApproval(approval.approvalId);
    final String? notice = controller.approvalNotice(approval.approvalId);
    final String targetLabel = controller.resolveApprovalTargetLabel(approval);
    final String formattedArgs = _formatArguments(approval.arguments);

    return Card(
      key: Key('approval_card_${approval.approvalId}'),
      color: scheme.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(
          color: approval.hasTaintWarning ? scheme.error : scheme.tertiary,
          width: 1.5,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Icon(
                  Icons.verified_user_outlined,
                  size: 20,
                  color: scheme.error,
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'Phê duyệt Bảo mật (${approval.riskTier.toUpperCase()})',
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
              ],
            ),
            if (approval.hasTaintWarning) ...<Widget>[
              const SizedBox(height: 8),
              Container(
                key: Key('approval_taint_warning_${approval.approvalId}'),
                width: double.infinity,
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: scheme.errorContainer,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Icon(
                      Icons.gpp_maybe_outlined,
                      size: 18,
                      color: scheme.onErrorContainer,
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        'Cảnh báo Taint Lock — Nguồn dữ liệu không tin cậy '
                        '(${approval.effectiveTaintSource}): Lệnh này phát sinh '
                        'sau khi đọc dữ liệu bên ngoài. Hãy kiểm tra kỹ tham số!',
                        style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: scheme.onErrorContainer,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ],
            const SizedBox(height: 8),
            Text(
              'Hành động: ${approval.toolName}',
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                fontWeight: FontWeight.w500,
              ),
            ),
            if (targetLabel.isNotEmpty) ...<Widget>[
              const SizedBox(height: 4),
              Text(
                'Đối tượng đích: $targetLabel',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
            if (formattedArgs.isNotEmpty) ...<Widget>[
              const SizedBox(height: 4),
              Text(
                'Tham số: $formattedArgs',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
            if (approval.expiresAt.isNotEmpty) ...<Widget>[
              const SizedBox(height: 4),
              Text(
                'Thời hạn hiệu lực: ${approval.expiresAt}',
                style: Theme.of(context).textTheme.labelSmall,
              ),
            ],
            if (notice != null && notice.isNotEmpty) ...<Widget>[
              const SizedBox(height: 8),
              Container(
                key: Key('approval_biometric_notice_${approval.approvalId}'),
                width: double.infinity,
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: scheme.errorContainer,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  notice,
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: scheme.onErrorContainer,
                  ),
                ),
              ),
            ],
            const SizedBox(height: 10),
            if (isPending)
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: <Widget>[
                  OutlinedButton.icon(
                    key: Key('approval_reject_${approval.approvalId}'),
                    onPressed: isBusy
                        ? null
                        : () => unawaited(controller.rejectRequest(approval)),
                    icon: const Icon(Icons.close, size: 18),
                    label: const Text('Từ chối'),
                  ),
                  const SizedBox(width: 8),
                  FilledButton.icon(
                    key: Key('approval_approve_${approval.approvalId}'),
                    onPressed: isBusy
                        ? null
                        : () => unawaited(controller.approveRequest(approval)),
                    icon: const Icon(Icons.fingerprint, size: 18),
                    label: const Text('Chấp thuận'),
                  ),
                ],
              )
            else
              Text(
                (decidedStatus ?? approval.status) == 'approved'
                    ? 'Trạng thái: Đã chấp thuận (xác thực chủ máy)'
                    : 'Trạng thái: Đã từ chối an toàn',
                style: Theme.of(context).textTheme.labelMedium?.copyWith(
                  fontWeight: FontWeight.w600,
                ),
              ),
          ],
        ),
      ),
    );
  }
}
