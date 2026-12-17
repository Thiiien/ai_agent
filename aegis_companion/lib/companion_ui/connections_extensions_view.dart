import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/device_onboarding_sheet.dart';
import 'package:flutter/material.dart';

class ConnectionsExtensionsView extends StatelessWidget {
  const ConnectionsExtensionsView({
    super.key,
    required this.controller,
    this.onOpenAddDevice,
  });

  final CompanionController controller;
  final VoidCallback? onOpenAddDevice;

  IconData _capabilityIcon(String capId) {
    switch (capId) {
      case 'notifications.read':
        return Icons.notifications_none_rounded;
      case 'calendar.read':
      case 'calendar.write':
        return Icons.calendar_month_outlined;
      case 'contacts.search':
        return Icons.contacts_outlined;
      case 'alarms.set':
        return Icons.alarm_rounded;
      case 'apps.launch':
        return Icons.apps_rounded;
      default:
        return Icons.tune_rounded;
    }
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final PairedCredentials? creds = controller.credentials;
    final CompanionDeviceProfile profile = controller.deviceProfile;
    final List<DeviceCapabilityDescriptor> visibleCapabilities = controller
        .supportedCapabilities
        .where((DeviceCapabilityDescriptor c) => c.supportedOnPlatform)
        .toList(growable: false);

    return RefreshIndicator(
      onRefresh: () => controller.refreshWorkspace(),
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: EdgeInsets.fromLTRB(
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.navBarScrollClearance(context),
        ),
        child: AegisResponsiveBody(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: <Widget>[
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(AegisSpacing.lg),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Row(
                        children: <Widget>[
                          Container(
                            width: 40,
                            height: 40,
                            decoration: BoxDecoration(
                              color: scheme.primaryContainer,
                              borderRadius: BorderRadius.circular(
                                AegisRadius.sm,
                              ),
                            ),
                            child: Icon(
                              Icons.hub_outlined,
                              size: 22,
                              color: scheme.onPrimaryContainer,
                            ),
                          ),
                          const SizedBox(width: AegisSpacing.md),
                          Expanded(
                            child: Text(
                              'Kết nối Assistant Core',
                              style: Theme.of(context).textTheme.titleMedium,
                            ),
                          ),
                          AegisStatusPill(
                            label: controller.isCoreOnline
                                ? (controller.isRealtimeConnected
                                      ? 'Trực tuyến'
                                      : 'Tiết kiệm pin')
                                : 'Ngoại tuyến',
                            icon: controller.isCoreOnline
                                ? Icons.check_circle_outline_rounded
                                : Icons.cloud_off_rounded,
                            backgroundColor: controller.isCoreOnline
                                ? semantic.successContainer
                                : semantic.dangerContainer,
                            foregroundColor: controller.isCoreOnline
                                ? semantic.onSuccessContainer
                                : semantic.onDangerContainer,
                          ),
                        ],
                      ),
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
                            _InfoMetaRow(
                              icon: Icons.dns_outlined,
                              text: 'Máy chủ: ${creds?.baseUrl ?? ""}',
                            ),
                            const SizedBox(height: AegisSpacing.xs),
                            _InfoMetaRow(
                              icon: Icons.person_outline_rounded,
                              text: 'Người dùng (User): ${creds?.userId ?? ""}',
                            ),
                            const SizedBox(height: AegisSpacing.xs),
                            _InfoMetaRow(
                              icon: Icons.smartphone_rounded,
                              text:
                                  'Thiết bị (Companion Device): ${profile.deviceName}',
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: AegisSpacing.md),
                      Text(
                        controller.isCoreOnline
                            ? (controller.isRealtimeConnected
                                  ? 'Trực tuyến (kênh điều phối thiết bị đang hoạt động)'
                                  : 'Trực tuyến (tạm nghỉ kênh chạy nền tiết kiệm pin)')
                            : 'Tạm thời ngoại tuyến',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                      const SizedBox(height: AegisSpacing.md),
                      OutlinedButton.icon(
                        key: const Key('unpair_button'),
                        onPressed: () => controller.unpair(),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: semantic.danger,
                          side: BorderSide(
                            color: semantic.danger.withValues(alpha: 0.45),
                          ),
                        ),
                        icon: const Icon(Icons.logout_rounded, size: 18),
                        label: const Text('Hủy ghép nối'),
                      ),
                    ],
                  ),
                ),
              ),
              if (controller.canOnboardDevices) ...<Widget>[
                const SizedBox(height: AegisSpacing.xl),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(AegisSpacing.lg),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Row(
                          children: <Widget>[
                            Container(
                              width: 40,
                              height: 40,
                              decoration: BoxDecoration(
                                color: scheme.secondaryContainer,
                                borderRadius: BorderRadius.circular(
                                  AegisRadius.sm,
                                ),
                              ),
                              child: Icon(
                                Icons.radar_rounded,
                                size: 22,
                                color: scheme.onSecondaryContainer,
                              ),
                            ),
                            const SizedBox(width: AegisSpacing.md),
                            Expanded(
                              child: Text(
                                'Quét & Thêm thiết bị',
                                style: Theme.of(context).textTheme.titleMedium,
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: AegisSpacing.sm),
                        Text(
                          'Quét thiết bị Wi-Fi cục bộ hoặc Bluetooth LE xung quanh và kết nối qua các Device Bridge đã đăng ký.',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                        const SizedBox(height: AegisSpacing.md),
                        FilledButton.icon(
                          key: const Key('profile_add_device_button'),
                          onPressed: () {
                            if (onOpenAddDevice != null) {
                              onOpenAddDevice!();
                              return;
                            }
                            unawaited(
                              showDeviceOnboardingSheet(
                                context: context,
                                controller: controller,
                              ),
                            );
                          },
                          icon: const Icon(Icons.add_circle_outline_rounded, size: 18),
                          label: const Text('+ Thêm thiết bị'),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
              if (profile.supportsBackgroundNotificationCollector) ...<Widget>[
                const SizedBox(height: AegisSpacing.xl),
                Card(
                  child: SwitchListTile(
                    key: const Key('background_notification_collector_switch'),
                    secondary: Icon(
                      Icons.battery_saver_rounded,
                      color: scheme.primary,
                    ),
                    title: const Text('Chạy nền gom thông báo'),
                    subtitle: const Text(
                      'Mặc định tắt để tiết kiệm tối đa pin. Chỉ bật khi cần giữ kết nối gom thông báo lúc tắt màn hình.',
                    ),
                    value: profile.backgroundNotificationCollectorEnabled,
                    onChanged: (bool next) {
                      controller.setBackgroundNotificationCollectorEnabled(
                        next,
                      );
                    },
                  ),
                ),
              ],
              if (visibleCapabilities.isNotEmpty) ...<Widget>[
                const SizedBox(height: AegisSpacing.xl),
                AegisSectionHeader(
                  title: 'Năng lực Thiết bị (Companion Device)',
                  icon: Icons.smartphone_rounded,
                  count: visibleCapabilities.length,
                ),
                const SizedBox(height: AegisSpacing.md),
                for (final DeviceCapabilityDescriptor cap
                    in visibleCapabilities)
                  Padding(
                    padding: const EdgeInsets.only(bottom: AegisSpacing.sm),
                    child: Card(
                      child: Padding(
                        padding: const EdgeInsets.all(AegisSpacing.md),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: <Widget>[
                            Row(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: <Widget>[
                                Container(
                                  width: 38,
                                  height: 38,
                                  decoration: BoxDecoration(
                                    color: cap.isActive
                                        ? scheme.primaryContainer
                                        : scheme.surfaceContainerLow,
                                    borderRadius: BorderRadius.circular(
                                      AegisRadius.sm,
                                    ),
                                  ),
                                  child: Icon(
                                    _capabilityIcon(cap.id),
                                    size: 20,
                                    color: cap.isActive
                                        ? scheme.onPrimaryContainer
                                        : semantic.mutedText,
                                  ),
                                ),
                                const SizedBox(width: AegisSpacing.md),
                                Expanded(
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: <Widget>[
                                      Text(
                                        cap.title,
                                        style: Theme.of(
                                          context,
                                        ).textTheme.titleSmall,
                                      ),
                                      const SizedBox(height: AegisSpacing.xs),
                                      Text(
                                        cap.description,
                                        style: Theme.of(
                                          context,
                                        ).textTheme.bodySmall,
                                      ),
                                    ],
                                  ),
                                ),
                                const SizedBox(width: AegisSpacing.sm),
                                Switch(
                                  key: Key('capability_switch_${cap.id}'),
                                  value: cap.isActive,
                                  onChanged: (bool next) {
                                    controller.toggleCapability(cap.id, next);
                                  },
                                ),
                              ],
                            ),
                            const SizedBox(height: AegisSpacing.sm),
                            Wrap(
                              spacing: AegisSpacing.sm,
                              runSpacing: AegisSpacing.xs,
                              crossAxisAlignment: WrapCrossAlignment.center,
                              children: <Widget>[
                                Text(
                                  'Risk Tier: ${cap.riskTier.toUpperCase()} • '
                                  '${cap.permissionGranted ? "Đã cấp quyền hệ thống" : "Chưa cấp quyền hệ thống"}',
                                  style: Theme.of(context).textTheme.labelSmall,
                                ),
                                if (!cap.permissionGranted)
                                  TextButton.icon(
                                    key: Key(
                                      'capability_permission_button_${cap.id}',
                                    ),
                                    onPressed: () {
                                      controller.requestCapabilityPermission(
                                        cap.id,
                                      );
                                    },
                                    icon: const Icon(
                                      Icons.security_rounded,
                                      size: 16,
                                    ),
                                    label: const Text('Cấp quyền hệ thống'),
                                  ),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class _InfoMetaRow extends StatelessWidget {
  const _InfoMetaRow({required this.icon, required this.text});

  final IconData icon;
  final String text;

  @override
  Widget build(BuildContext context) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    return Row(
      children: <Widget>[
        Icon(icon, size: 16, color: semantic.mutedText),
        const SizedBox(width: AegisSpacing.sm),
        Expanded(
          child: Text(
            text,
            style: Theme.of(context).textTheme.bodySmall?.copyWith(
              color: Theme.of(context).colorScheme.onSurface,
            ),
          ),
        ),
      ],
    );
  }
}
