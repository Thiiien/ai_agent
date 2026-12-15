import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter/material.dart';

class ConnectionsExtensionsView extends StatelessWidget {
  const ConnectionsExtensionsView({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  Widget build(BuildContext context) {
    final PairedCredentials? creds = controller.credentials;
    final CompanionDeviceProfile profile = controller.deviceProfile;
    final List<DeviceCapabilityDescriptor> visibleCapabilities = controller
        .supportedCapabilities
        .where((DeviceCapabilityDescriptor c) => c.supportedOnPlatform)
        .toList(growable: false);

    return ListView(
      padding: const EdgeInsets.all(16),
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
    );
  }
}
