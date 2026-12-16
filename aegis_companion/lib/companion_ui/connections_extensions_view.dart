import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/approval_request_card.dart';
import 'package:flutter/material.dart';

enum _DeviceFilter { all, actionable, sensors, highRisk }

class ConnectionsExtensionsView extends StatefulWidget {
  const ConnectionsExtensionsView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  State<ConnectionsExtensionsView> createState() =>
      _ConnectionsExtensionsViewState();
}

class _ConnectionsExtensionsViewState extends State<ConnectionsExtensionsView> {
  final TextEditingController _deviceSearchController = TextEditingController();
  String _deviceQuery = '';
  _DeviceFilter _deviceFilter = _DeviceFilter.all;
  bool _devicesExpanded = true;

  @override
  void dispose() {
    _deviceSearchController.dispose();
    super.dispose();
  }

  List<ConnectedDevice> _filterDevices(List<ConnectedDevice> devices) {
    final String needle = _deviceQuery.trim().toLowerCase();
    return devices
        .where((ConnectedDevice d) {
          switch (_deviceFilter) {
            case _DeviceFilter.all:
              break;
            case _DeviceFilter.actionable:
              if (d.controlType == 'sensor') {
                return false;
              }
            case _DeviceFilter.sensors:
              if (d.controlType != 'sensor') {
                return false;
              }
            case _DeviceFilter.highRisk:
              if (d.riskTier.toLowerCase() != 'high') {
                return false;
              }
          }
          if (needle.isEmpty) {
            return true;
          }
          return d.name.toLowerCase().contains(needle) ||
              d.deviceId.toLowerCase().contains(needle) ||
              d.groupLabel.toLowerCase().contains(needle);
        })
        .toList(growable: false);
  }

  Map<String, List<ConnectedDevice>> _groupDevices(
    List<ConnectedDevice> devices,
  ) {
    final Map<String, List<ConnectedDevice>> grouped =
        <String, List<ConnectedDevice>>{};
    for (final ConnectedDevice device in devices) {
      grouped
          .putIfAbsent(device.groupLabel, () => <ConnectedDevice>[])
          .add(device);
    }
    return grouped;
  }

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
    final CompanionController controller = widget.controller;
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final PairedCredentials? creds = controller.credentials;
    final CompanionDeviceProfile profile = controller.deviceProfile;
    final List<DeviceCapabilityDescriptor> visibleCapabilities = controller
        .supportedCapabilities
        .where((DeviceCapabilityDescriptor c) => c.supportedOnPlatform)
        .toList(growable: false);
    final List<ApprovalRequestInfo> pendingApprovals =
        controller.pendingApprovals;
    final List<BridgeAlertEvent> alerts = controller.bridgeAlerts;
    final List<ConnectedDevice> connectedDevices = controller.connectedDevices;
    final List<ConnectedDevice> filteredDevices = _filterDevices(
      connectedDevices,
    );
    final Map<String, List<ConnectedDevice>> groupedDevices = _groupDevices(
      filteredDevices,
    );
    final bool showDeviceToolbar = connectedDevices.length >= 6;

    return RefreshIndicator(
      onRefresh: () => controller.refreshWorkspace(),
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.lg,
          AegisSpacing.xxl,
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
              if (pendingApprovals.isNotEmpty) ...<Widget>[
                const SizedBox(height: AegisSpacing.xl),
                AegisSectionHeader(
                  title: 'Phê duyệt đang chờ',
                  icon: Icons.verified_user_outlined,
                  count: pendingApprovals.length,
                ),
                const SizedBox(height: AegisSpacing.md),
                for (final ApprovalRequestInfo approval in pendingApprovals)
                  ApprovalRequestCard(
                    approval: approval,
                    controller: controller,
                  ),
              ],
              if (alerts.isNotEmpty) ...<Widget>[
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
                      for (final BridgeAlertEvent alert in alerts.take(5))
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
              if (connectedDevices.isNotEmpty) ...<Widget>[
                const SizedBox(height: AegisSpacing.xl),
                Container(
                  key: const Key('connected_devices_section'),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: <Widget>[
                      AegisSectionHeader(
                        title: 'Tiện ích Thiết bị Mở rộng (Connected Device)',
                        icon: Icons.devices_other_rounded,
                        count: connectedDevices.length,
                        trailing: showDeviceToolbar
                            ? TextButton.icon(
                                onPressed: () {
                                  setState(() {
                                    _devicesExpanded = !_devicesExpanded;
                                  });
                                },
                                icon: Icon(
                                  _devicesExpanded
                                      ? Icons.expand_less_rounded
                                      : Icons.expand_more_rounded,
                                  size: 18,
                                ),
                                label: Text(
                                  _devicesExpanded ? 'Thu gọn' : 'Mở rộng',
                                ),
                              )
                            : null,
                      ),
                      if (_devicesExpanded) ...<Widget>[
                        if (showDeviceToolbar) ...<Widget>[
                          const SizedBox(height: AegisSpacing.md),
                          TextField(
                            controller: _deviceSearchController,
                            onChanged: (String v) {
                              setState(() {
                                _deviceQuery = v;
                              });
                            },
                            decoration: InputDecoration(
                              hintText: 'Tìm thiết bị theo tên hoặc nhóm...',
                              prefixIcon: const Icon(Icons.search_rounded),
                              suffixIcon: _deviceQuery.isNotEmpty
                                  ? IconButton(
                                      tooltip: 'Xóa tìm kiếm',
                                      onPressed: () {
                                        _deviceSearchController.clear();
                                        setState(() {
                                          _deviceQuery = '';
                                        });
                                      },
                                      icon: const Icon(Icons.close_rounded),
                                    )
                                  : null,
                            ),
                          ),
                          const SizedBox(height: AegisSpacing.sm),
                          SingleChildScrollView(
                            scrollDirection: Axis.horizontal,
                            child: Row(
                              children: <Widget>[
                                _buildFilterChip('Tất cả', _DeviceFilter.all),
                                const SizedBox(width: AegisSpacing.sm),
                                _buildFilterChip(
                                  'Điều khiển',
                                  _DeviceFilter.actionable,
                                ),
                                const SizedBox(width: AegisSpacing.sm),
                                _buildFilterChip(
                                  'Cảm biến',
                                  _DeviceFilter.sensors,
                                ),
                                const SizedBox(width: AegisSpacing.sm),
                                _buildFilterChip(
                                  'Rủi ro cao',
                                  _DeviceFilter.highRisk,
                                ),
                              ],
                            ),
                          ),
                        ],
                        const SizedBox(height: AegisSpacing.md),
                        if (groupedDevices.isEmpty)
                          Card(
                            child: Padding(
                              padding: const EdgeInsets.all(AegisSpacing.lg),
                              child: Text(
                                'Không tìm thấy thiết bị nào khớp bộ lọc hiện tại.',
                                style: Theme.of(context).textTheme.bodyMedium
                                    ?.copyWith(color: semantic.mutedText),
                              ),
                            ),
                          )
                        else
                          for (final MapEntry<String, List<ConnectedDevice>>
                              group
                              in groupedDevices.entries) ...<Widget>[
                            Padding(
                              padding: const EdgeInsets.only(
                                top: AegisSpacing.sm,
                                bottom: AegisSpacing.sm,
                              ),
                              child: Text(
                                group.key,
                                style: Theme.of(context).textTheme.labelLarge
                                    ?.copyWith(color: semantic.mutedText),
                              ),
                            ),
                            for (final ConnectedDevice device in group.value)
                              Padding(
                                padding: const EdgeInsets.only(
                                  bottom: AegisSpacing.sm,
                                ),
                                child: _ConnectedDeviceExtensionCard(
                                  device: device,
                                  controller: controller,
                                ),
                              ),
                          ],
                      ],
                    ],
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
              const SizedBox(height: AegisSpacing.xl),
              if (visibleCapabilities.isNotEmpty) ...<Widget>[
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
                const SizedBox(height: AegisSpacing.md),
              ],
              if (connectedDevices.isEmpty)
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(AegisSpacing.lg),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Icon(
                          Icons.info_outline_rounded,
                          size: 20,
                          color: scheme.primary,
                        ),
                        const SizedBox(width: AegisSpacing.md),
                        Expanded(
                          child: Text(
                            'Aegis tập trung vào Trợ lý Cá nhân. Tiện ích thiết bị mở rộng chỉ tự động hiển thị khi tài khoản User được cấp quyền qua Device Bridge.',
                            style: Theme.of(context).textTheme.bodyMedium,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildFilterChip(String label, _DeviceFilter value) {
    return ChoiceChip(
      label: Text(label),
      selected: _deviceFilter == value,
      onSelected: (_) {
        setState(() {
          _deviceFilter = value;
        });
      },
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

class _ConnectedDeviceExtensionCard extends StatelessWidget {
  const _ConnectedDeviceExtensionCard({
    required this.device,
    required this.controller,
  });

  final ConnectedDevice device;
  final CompanionController controller;

  IconData _deviceIcon() {
    final String id = device.deviceId.toLowerCase();
    if (id.contains('lock.')) {
      return Icons.lock_outline_rounded;
    }
    if (id.contains('alarm_control_panel')) {
      return Icons.security_rounded;
    }
    if (id.contains('garage') || id.contains('gate')) {
      return Icons.garage_outlined;
    }
    if (id.contains('light.')) {
      return Icons.lightbulb_outline_rounded;
    }
    if (id.contains('climate.') || id.contains('thermostat')) {
      return Icons.thermostat_outlined;
    }
    if (id.contains('fan.')) {
      return Icons.wind_power_rounded;
    }
    if (id.contains('cover.') || id.contains('curtain') || id.contains('blind')) {
      return Icons.blinds_outlined;
    }
    if (device.controlType == 'sensor') {
      return Icons.sensors_rounded;
    }
    if (device.controlType == 'button') {
      return Icons.smart_button_rounded;
    }
    return Icons.power_settings_new_rounded;
  }

  @override
  Widget build(BuildContext context) {
    final bool isHighRisk = device.riskTier == 'high';
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isActiveToggle =
        device.controlType == 'toggle' && device.isToggleOn;

    return Card(
      key: Key('connected_device_card_${device.deviceId}'),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.md),
        side: BorderSide(
          color: isHighRisk
              ? semantic.danger.withValues(alpha: 0.45)
              : semantic.cardBorder,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(
          horizontal: AegisSpacing.md + 2,
          vertical: AegisSpacing.md,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Container(
                  width: 38,
                  height: 38,
                  decoration: BoxDecoration(
                    color: isHighRisk
                        ? semantic.dangerContainer
                        : (isActiveToggle
                              ? scheme.primaryContainer
                              : scheme.surfaceContainerLow),
                    borderRadius: BorderRadius.circular(AegisRadius.sm),
                  ),
                  child: Icon(
                    _deviceIcon(),
                    size: 20,
                    color: isHighRisk
                        ? semantic.onDangerContainer
                        : (isActiveToggle
                              ? scheme.onPrimaryContainer
                              : semantic.mutedText),
                  ),
                ),
                const SizedBox(width: AegisSpacing.md),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        device.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: Theme.of(context).textTheme.titleSmall,
                      ),
                      const SizedBox(height: 2),
                      Text(
                        device.controlType == 'slider' ||
                                device.controlType == 'sensor'
                            ? 'Risk Tier: ${device.riskTier.toUpperCase()}'
                            : 'Trạng thái: ${device.displayValue} • '
                                  'Risk Tier: ${device.riskTier.toUpperCase()}',
                        style: Theme.of(context).textTheme.labelSmall?.copyWith(
                          color: isHighRisk ? semantic.danger : null,
                          fontWeight: isHighRisk ? FontWeight.w700 : null,
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: AegisSpacing.sm),
                _buildTrailingControl(context),
              ],
            ),
            if (device.controlType == 'slider')
              _ConnectedDeviceSliderControl(
                device: device,
                controller: controller,
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildTrailingControl(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    switch (device.controlType) {
      case 'toggle':
        return Switch(
          key: Key('connected_device_toggle_${device.deviceId}'),
          value: device.isToggleOn,
          onChanged: (bool next) {
            unawaited(
              controller.controlConnectedDevice(
                device,
                action: next ? 'turn_on' : 'turn_off',
              ),
            );
          },
        );
      case 'button':
        final String rawLabel =
            ((device.attributes['action_label'] as String?) ?? '').trim();
        final String label = rawLabel.isNotEmpty ? rawLabel : 'Kích hoạt';
        return FilledButton.tonalIcon(
          key: Key('connected_device_button_${device.deviceId}'),
          onPressed: () {
            unawaited(
              controller.controlConnectedDevice(device, action: 'trigger'),
            );
          },
          icon: const Icon(Icons.play_arrow_rounded, size: 18),
          label: Text(label),
        );
      case 'sensor':
        return Container(
          key: Key('connected_device_sensor_${device.deviceId}'),
          padding: const EdgeInsets.symmetric(
            horizontal: AegisSpacing.md,
            vertical: AegisSpacing.xs + 2,
          ),
          decoration: BoxDecoration(
            color: scheme.surfaceContainerLow,
            borderRadius: BorderRadius.circular(AegisRadius.pill),
            border: Border.all(color: semantic.cardBorder),
          ),
          child: Text(
            device.displayValue,
            style: Theme.of(context).textTheme.labelMedium,
          ),
        );
      case 'slider':
      default:
        return Container(
          padding: const EdgeInsets.symmetric(
            horizontal: AegisSpacing.sm + 2,
            vertical: AegisSpacing.xs,
          ),
          decoration: BoxDecoration(
            color: scheme.primaryContainer,
            borderRadius: BorderRadius.circular(AegisRadius.pill),
          ),
          child: Text(
            device.displayValue,
            style: Theme.of(context).textTheme.labelMedium?.copyWith(
              color: scheme.onPrimaryContainer,
            ),
          ),
        );
    }
  }
}

class _ConnectedDeviceSliderControl extends StatefulWidget {
  const _ConnectedDeviceSliderControl({
    required this.device,
    required this.controller,
  });

  final ConnectedDevice device;
  final CompanionController controller;

  @override
  State<_ConnectedDeviceSliderControl> createState() =>
      _ConnectedDeviceSliderControlState();
}

class _ConnectedDeviceSliderControlState
    extends State<_ConnectedDeviceSliderControl> {
  double? _draftValue;

  @override
  void didUpdateWidget(covariant _ConnectedDeviceSliderControl oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.device.state != widget.device.state ||
        oldWidget.device.sliderValue != widget.device.sliderValue) {
      _draftValue = null;
    }
  }

  @override
  Widget build(BuildContext context) {
    final ConnectedDevice device = widget.device;
    final double min = device.sliderMin;
    final double max = device.sliderMax;
    final double current = (_draftValue ?? device.sliderValue).clamp(min, max);
    final int? divisions =
        (device.sliderUsesIntegerSteps && (max - min).round() <= 200)
        ? (max - min).round()
        : null;

    return Slider(
      key: Key('connected_device_slider_${device.deviceId}'),
      min: min,
      max: max,
      divisions: divisions,
      value: current,
      label: device.unit.isNotEmpty
          ? '${device.sliderUsesIntegerSteps ? current.round() : current.toStringAsFixed(1)} ${device.unit}'
          : current.toStringAsFixed(1),
      onChanged: (double next) {
        setState(() {
          _draftValue = next;
        });
      },
      onChangeEnd: (double committed) {
        final Object formatted = device.sliderUsesIntegerSteps
            ? committed.round()
            : double.parse(committed.toStringAsFixed(1));
        setState(() {
          _draftValue = null;
        });
        unawaited(
          widget.controller.controlConnectedDevice(
            device,
            action: 'set_value',
            value: formatted,
          ),
        );
      },
    );
  }
}
