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
    final List<DeviceCapabilityDescriptor> visibleCapabilities = controller
        .supportedCapabilities
        .where((DeviceCapabilityDescriptor c) => c.supportedOnPlatform)
        .toList();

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
                    Text(
                      controller.isCoreOnline
                          ? 'Trực tuyến'
                          : 'Tạm thời ngoại tuyến',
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
        const SizedBox(height: 16),
        if (visibleCapabilities.isNotEmpty) ...<Widget>[
          Text(
            'Năng lực Thiết bị (Companion Device)',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          for (final DeviceCapabilityDescriptor cap in visibleCapabilities)
            Card(
              child: ListTile(
                title: Text(cap.title),
                subtitle: Text(cap.description),
                trailing: Icon(
                  cap.enabled
                      ? Icons.toggle_on_outlined
                      : Icons.toggle_off_outlined,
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
