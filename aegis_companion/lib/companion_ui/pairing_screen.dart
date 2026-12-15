import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:flutter/material.dart';

class PairingScreen extends StatefulWidget {
  const PairingScreen({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  State<PairingScreen> createState() => _PairingScreenState();
}

class _PairingScreenState extends State<PairingScreen> {
  final TextEditingController _qrOrUriController = TextEditingController();
  final TextEditingController _baseUrlController = TextEditingController();
  final TextEditingController _userIdController = TextEditingController();
  final TextEditingController _tokenController = TextEditingController();
  bool _useSeparateFields = false;

  @override
  void dispose() {
    _qrOrUriController.dispose();
    _baseUrlController.dispose();
    _userIdController.dispose();
    _tokenController.dispose();
    super.dispose();
  }

  Future<void> _submitManual() async {
    if (_useSeparateFields) {
      await widget.controller.pairWithManualFields(
        baseUrl: _baseUrlController.text,
        userId: _userIdController.text,
        token: _tokenController.text,
      );
      return;
    }
    await widget.controller.pairWithRawPayload(_qrOrUriController.text);
  }

  @override
  Widget build(BuildContext context) {
    final String? error = widget.controller.pairingError;
    final bool busy = widget.controller.isBusy;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Aegis — Ghép nối Trợ lý Cá nhân'),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Text(
              'Quét Mã QR Ghép nối từ Owner Console để kết nối bảo mật 1 chạm với Assistant Core.',
              style: Theme.of(context).textTheme.bodyLarge,
            ),
            const SizedBox(height: 16),
            if (error != null) ...<Widget>[
              Container(
                key: const Key('pairing_error_banner'),
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: Theme.of(context).colorScheme.errorContainer,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  error,
                  style: TextStyle(
                    color: Theme.of(context).colorScheme.onErrorContainer,
                  ),
                ),
              ),
              const SizedBox(height: 16),
            ],
            FilledButton.icon(
              key: const Key('pairing_scan_qr_button'),
              onPressed: busy ? null : () => widget.controller.scanAndPair(),
              icon: const Icon(Icons.qr_code_scanner),
              label: const Text('Quét Mã QR Ghép nối'),
            ),
            const SizedBox(height: 24),
            const Divider(),
            const SizedBox(height: 12),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: <Widget>[
                Text(
                  'Nhập tay dự phòng',
                  style: Theme.of(context).textTheme.titleMedium,
                ),
                TextButton(
                  key: const Key('toggle_manual_mode_button'),
                  onPressed: busy
                      ? null
                      : () {
                          setState(() {
                            _useSeparateFields = !_useSeparateFields;
                          });
                        },
                  child: Text(
                    _useSeparateFields
                        ? 'Dán gói QR / URI'
                        : 'Nhập từng trường',
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            if (!_useSeparateFields)
              TextField(
                key: const Key('manual_qr_or_uri_field'),
                controller: _qrOrUriController,
                enabled: !busy,
                maxLines: 3,
                decoration: const InputDecoration(
                  labelText: 'Gói Mã QR JSON (aegis.pair.v1) hoặc aegis://pair',
                  border: OutlineInputBorder(),
                ),
              )
            else ...<Widget>[
              TextField(
                key: const Key('manual_base_url_field'),
                controller: _baseUrlController,
                enabled: !busy,
                decoration: const InputDecoration(
                  labelText: 'Địa chỉ Assistant Core (http://...)',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 12),
              TextField(
                key: const Key('manual_user_id_field'),
                controller: _userIdController,
                enabled: !busy,
                decoration: const InputDecoration(
                  labelText: 'Mã định danh User',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 12),
              TextField(
                key: const Key('manual_token_field'),
                controller: _tokenController,
                enabled: !busy,
                obscureText: true,
                decoration: const InputDecoration(
                  labelText: 'Khóa truy cập (Bearer Token)',
                  border: OutlineInputBorder(),
                ),
              ),
            ],
            const SizedBox(height: 12),
            OutlinedButton.icon(
              key: const Key('manual_pair_submit_button'),
              onPressed: busy ? null : _submitManual,
              icon: const Icon(Icons.verified_user_outlined),
              label: const Text('Xác thực & Ghép nối'),
            ),
          ],
        ),
      ),
    );
  }
}
