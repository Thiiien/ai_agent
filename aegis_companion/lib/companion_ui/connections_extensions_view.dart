import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/approval_request_card.dart';
import 'package:flutter/material.dart';

class ConnectionsExtensionsView extends StatelessWidget {
  const ConnectionsExtensionsView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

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

  @override
  Widget build(BuildContext context) {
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
    final Map<String, List<ConnectedDevice>> groupedDevices = _groupDevices(
      connectedDevices,
    );

    return SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Card(
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    'Kết nối Assistant Core',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 8),
                  Text('Máy chủ: ${creds?.baseUrl ?? ""}'),
                  Text('Người dùng (User): ${creds?.userId ?? ""}'),
                  Text('Thiết bị (Companion Device): ${profile.deviceName}'),
                  const SizedBox(height: 8),
                  Row(
                    children: <Widget>[
                      Icon(
                        controller.isCoreOnline
                            ? Icons.check_circle
                            : Icons.cloud_off,
                        size: 18,
                        color: controller.isCoreOnline
                            ? Colors.green
                            : Theme.of(context).colorScheme.error,
                      ),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          controller.isCoreOnline
                              ? (controller.isRealtimeConnected
                                    ? 'Trực tuyến (kênh điều phối thiết bị đang hoạt động)'
                                    : 'Trực tuyến (tạm nghỉ kênh chạy nền tiết kiệm pin)')
                              : 'Tạm thời ngoại tuyến',
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                  OutlinedButton.icon(
                    key: const Key('unpair_button'),
                    onPressed: () => controller.unpair(),
                    icon: const Icon(Icons.logout),
                    label: const Text('Hủy ghép nối'),
                  ),
                ],
              ),
            ),
          ),
          if (pendingApprovals.isNotEmpty) ...<Widget>[
            const SizedBox(height: 16),
            for (final ApprovalRequestInfo approval in pendingApprovals)
              ApprovalRequestCard(
                approval: approval,
                controller: controller,
              ),
          ],
          if (alerts.isNotEmpty) ...<Widget>[
            const SizedBox(height: 16),
            Container(
              key: const Key('bridge_alerts_section'),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  Text(
                    'Cảnh báo Thời gian thực (Device Bridge)',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 8),
                  for (final BridgeAlertEvent alert in alerts.take(5))
                    _BridgeAlertCard(alert: alert),
                ],
              ),
            ),
          ],
          if (connectedDevices.isNotEmpty) ...<Widget>[
            const SizedBox(height: 16),
            Container(
              key: const Key('connected_devices_section'),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  Text(
                    'Tiện ích Thiết bị Mở rộng (Connected Device)',
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  const SizedBox(height: 8),
                  for (final MapEntry<String, List<ConnectedDevice>> group
                      in groupedDevices.entries) ...<Widget>[
                    Padding(
                      padding: const EdgeInsets.only(top: 6, bottom: 4),
                      child: Text(
                        group.key,
                        style: Theme.of(context).textTheme.labelLarge,
                      ),
                    ),
                    for (final ConnectedDevice device in group.value)
                      _ConnectedDeviceExtensionCard(
                        device: device,
                        controller: controller,
                      ),
                  ],
                ],
              ),
            ),
          ],
          if (profile.supportsBackgroundNotificationCollector) ...<Widget>[
            const SizedBox(height: 16),
            Card(
              child: SwitchListTile(
                key: const Key('background_notification_collector_switch'),
                title: const Text('Chạy nền gom thông báo'),
                subtitle: const Text(
                  'Mặc định tắt để tiết kiệm tối đa pin. Chỉ bật khi cần giữ kết nối gom thông báo lúc tắt màn hình.',
                ),
                value: profile.backgroundNotificationCollectorEnabled,
                onChanged: (bool next) {
                  controller.setBackgroundNotificationCollectorEnabled(next);
                },
              ),
            ),
          ],
          const SizedBox(height: 16),
          if (visibleCapabilities.isNotEmpty) ...<Widget>[
            Text(
              'Năng lực Thiết bị (Companion Device)',
              style: Theme.of(context).textTheme.titleMedium,
            ),
            const SizedBox(height: 8),
            for (final DeviceCapabilityDescriptor cap in visibleCapabilities)
              Card(
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 12,
                    vertical: 8,
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Row(
                        children: <Widget>[
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: <Widget>[
                                Text(
                                  cap.title,
                                  style: Theme.of(context).textTheme.titleSmall,
                                ),
                                const SizedBox(height: 4),
                                Text(
                                  cap.description,
                                  style: Theme.of(context).textTheme.bodySmall,
                                ),
                              ],
                            ),
                          ),
                          Switch(
                            key: Key('capability_switch_${cap.id}'),
                            value: cap.isActive,
                            onChanged: (bool next) {
                              controller.toggleCapability(cap.id, next);
                            },
                          ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Row(
                        children: <Widget>[
                          Text(
                            'Risk Tier: ${cap.riskTier.toUpperCase()} • '
                            '${cap.permissionGranted ? "Đã cấp quyền hệ thống" : "Chưa cấp quyền hệ thống"}',
                            style: Theme.of(context).textTheme.labelSmall,
                          ),
                          const Spacer(),
                          if (!cap.permissionGranted)
                            TextButton.icon(
                              key: Key('capability_permission_button_${cap.id}'),
                              onPressed: () {
                                controller.requestCapabilityPermission(cap.id);
                              },
                              icon: const Icon(Icons.security, size: 16),
                              label: const Text('Cấp quyền hệ thống'),
                            ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
            const SizedBox(height: 16),
          ],
          if (connectedDevices.isEmpty)
            Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Text(
                  'Aegis tập trung vào Trợ lý Cá nhân. Tiện ích thiết bị mở rộng chỉ tự động hiển thị khi tài khoản User được cấp quyền qua Device Bridge.',
                  style: Theme.of(context).textTheme.bodyMedium,
                ),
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
    final String sev = alert.severity.toLowerCase();
    final Color containerColor = sev == 'critical'
        ? scheme.errorContainer
        : (sev == 'warning'
              ? Colors.amber.shade100
              : scheme.secondaryContainer);
    final Color textColor = sev == 'critical'
        ? scheme.onErrorContainer
        : (sev == 'warning'
              ? Colors.amber.shade900
              : scheme.onSecondaryContainer);
    final IconData icon = sev == 'critical'
        ? Icons.warning_amber_rounded
        : (sev == 'warning'
              ? Icons.report_problem_outlined
              : Icons.notifications_active_outlined);

    return Card(
      color: containerColor,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Icon(icon, color: textColor, size: 20),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    alert.title,
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                      color: textColor,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  if (alert.message.isNotEmpty) ...<Widget>[
                    const SizedBox(height: 2),
                    Text(
                      alert.message,
                      style: Theme.of(
                        context,
                      ).textTheme.bodySmall?.copyWith(color: textColor),
                    ),
                  ],
                  const SizedBox(height: 4),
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

  @override
  Widget build(BuildContext context) {
    final bool isHighRisk = device.riskTier == 'high';
    final ColorScheme scheme = Theme.of(context).colorScheme;

    return Card(
      key: Key('connected_device_card_${device.deviceId}'),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        device.name,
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
                          color: isHighRisk ? scheme.error : null,
                        ),
                      ),
                    ],
                  ),
                ),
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
          icon: const Icon(Icons.play_arrow, size: 18),
          label: Text(label),
        );
      case 'sensor':
        return Container(
          key: Key('connected_device_sensor_${device.deviceId}'),
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          decoration: BoxDecoration(
            color: Theme.of(context).colorScheme.surfaceContainerHighest,
            borderRadius: BorderRadius.circular(16),
          ),
          child: Text(
            device.displayValue,
            style: Theme.of(context).textTheme.labelMedium,
          ),
        );
      case 'slider':
      default:
        return Text(
          device.displayValue,
          style: Theme.of(context).textTheme.labelLarge,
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
