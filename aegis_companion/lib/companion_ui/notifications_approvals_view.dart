import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/approval_request_card.dart';
import 'package:flutter/material.dart';

class NotificationsApprovalsView extends StatelessWidget {
  const NotificationsApprovalsView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  Widget build(BuildContext context) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final List<ApprovalRequestInfo> pendingApprovals =
        controller.pendingApprovals;
    final List<BridgeAlertEvent> alerts = controller.bridgeAlerts;
    final bool isEmpty = pendingApprovals.isEmpty && alerts.isEmpty;

    return RefreshIndicator(
      onRefresh: () => controller.refreshWorkspace(),
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: EdgeInsets.fromLTRB(
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.navBarScrollClearance(context),
        ),
        children: <Widget>[
          AegisResponsiveBody(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                if (pendingApprovals.isNotEmpty) ...<Widget>[
                  Container(
                    key: const Key('pending_approvals_section'),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: <Widget>[
                        AegisSectionHeader(
                          title: 'Phê duyệt Bảo mật (Approval Request)',
                          icon: Icons.verified_user_outlined,
                          count: pendingApprovals.length,
                        ),
                        const SizedBox(height: AegisSpacing.md),
                        for (final ApprovalRequestInfo approval
                            in pendingApprovals)
                          ApprovalRequestCard(
                            approval: approval,
                            controller: controller,
                          ),
                      ],
                    ),
                  ),
                ],
                if (alerts.isNotEmpty) ...<Widget>[
                  if (pendingApprovals.isNotEmpty)
                    const SizedBox(height: AegisSpacing.xl),
                  Container(
                    key: const Key('bridge_alerts_section'),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: <Widget>[
                        AegisSectionHeader(
                          title: 'Cảnh báo Thời gian thực (Device Bridge)',
                          icon: Icons.notifications_active_outlined,
                          count: alerts.length,
                        ),
                        const SizedBox(height: AegisSpacing.md),
                        for (final BridgeAlertEvent alert in alerts)
                          Padding(
                            padding: const EdgeInsets.only(
                              bottom: AegisSpacing.sm,
                            ),
                            child: _BridgeAlertCard(alert: alert),
                          ),
                      ],
                    ),
                  ),
                ],
                if (isEmpty)
                  Card(
                    child: Padding(
                      padding: const EdgeInsets.symmetric(
                        horizontal: AegisSpacing.lg,
                        vertical: AegisSpacing.xxl,
                      ),
                      child: Column(
                        children: <Widget>[
                          Icon(
                            Icons.notifications_none_rounded,
                            size: 32,
                            color: semantic.mutedText,
                          ),
                          const SizedBox(height: AegisSpacing.md),
                          Text(
                            'Chưa có yêu cầu phê duyệt hay cảnh báo nào.',
                            textAlign: TextAlign.center,
                            style: Theme.of(context).textTheme.titleSmall,
                          ),
                          const SizedBox(height: AegisSpacing.xs),
                          Text(
                            'Mọi phê duyệt sinh trắc học mức HIGH, cảnh báo Taint Lock và sự kiện thời gian thực từ Device Bridge sẽ xuất hiện tại đây.',
                            textAlign: TextAlign.center,
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ],
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _BridgeAlertCard extends StatelessWidget {
  const _BridgeAlertCard({required this.alert});

  final BridgeAlertEvent alert;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final String sev = alert.severity.toLowerCase();
    final Color containerColor = sev == 'critical'
        ? semantic.dangerContainer
        : (sev == 'warning'
              ? semantic.warningContainer
              : scheme.secondaryContainer);
    final Color textColor = sev == 'critical'
        ? semantic.onDangerContainer
        : (sev == 'warning'
              ? semantic.onWarningContainer
              : scheme.onSecondaryContainer);
    final Color borderColor = sev == 'critical'
        ? semantic.danger.withValues(alpha: 0.4)
        : (sev == 'warning'
              ? semantic.warning.withValues(alpha: 0.4)
              : scheme.secondary.withValues(alpha: 0.35));
    final IconData icon = sev == 'critical'
        ? Icons.warning_amber_rounded
        : (sev == 'warning'
              ? Icons.report_problem_outlined
              : Icons.notifications_active_outlined);

    return Card(
      color: containerColor,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.md),
        side: BorderSide(color: borderColor),
      ),
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.md),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Icon(icon, color: textColor, size: 20),
            const SizedBox(width: AegisSpacing.md),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    alert.title,
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                      color: textColor,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  if (alert.message.isNotEmpty) ...<Widget>[
                    const SizedBox(height: AegisSpacing.xs),
                    Text(
                      alert.message,
                      style: Theme.of(
                        context,
                      ).textTheme.bodySmall?.copyWith(color: textColor),
                    ),
                  ],
                  const SizedBox(height: AegisSpacing.xs),
                  Text(
                    '${alert.severity.toUpperCase()} • ${alert.deviceId}',
                    style: Theme.of(
                      context,
                    ).textTheme.labelSmall?.copyWith(color: textColor),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}
