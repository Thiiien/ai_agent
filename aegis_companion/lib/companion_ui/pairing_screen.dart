import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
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
  bool _obscureToken = true;
  QrPairingPayload? _syncedDraft;

  void _syncDraftFieldsIfNeeded() {
    final QrPairingPayload? draft = widget.controller.pendingPairingDraft;
    if (identical(draft, _syncedDraft)) {
      return;
    }
    _syncedDraft = draft;
    if (draft == null) {
      return;
    }
    _qrOrUriController.text =
        widget.controller.pendingPairingRawPayload ??
        'aegis://pair?base_url=${Uri.encodeQueryComponent(draft.baseUrl)}'
            '&user_id=${Uri.encodeQueryComponent(draft.userId)}'
            '&token=${Uri.encodeQueryComponent(draft.token)}';
    _baseUrlController.text = draft.baseUrl;
    _userIdController.text = draft.userId;
    _tokenController.text = draft.token;
  }

  void _dismissDraft() {
    widget.controller.dismissPendingPairingDraft();
    setState(() {
      _syncedDraft = null;
      _qrOrUriController.clear();
      _baseUrlController.clear();
      _userIdController.clear();
      _tokenController.clear();
    });
  }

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
    _syncDraftFieldsIfNeeded();
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final QrPairingPayload? draft = widget.controller.pendingPairingDraft;
    final String? error = widget.controller.pairingError;
    final bool busy = widget.controller.isBusy;

    return Scaffold(
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.symmetric(
            horizontal: AegisSpacing.lg,
            vertical: AegisSpacing.md,
          ),
          child: AegisResponsiveBody(
            maxWidth: 520,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Container(
                      width: 48,
                      height: 48,
                      decoration: BoxDecoration(
                        color: scheme.primaryContainer,
                        borderRadius: BorderRadius.circular(AegisRadius.md),
                        border: Border.all(
                          color: scheme.primary.withValues(alpha: 0.25),
                        ),
                      ),
                      child: Icon(
                        Icons.shield_outlined,
                        size: 26,
                        color: scheme.onPrimaryContainer,
                      ),
                    ),
                    const SizedBox(width: AegisSpacing.md),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          Text(
                            'Aegis — Ghép nối Trợ lý Cá nhân',
                            style: Theme.of(context).textTheme.titleLarge,
                          ),
                          const SizedBox(height: 2),
                          Text(
                            'Quét Mã QR Ghép nối từ Owner Console để kết nối bảo mật 1 chạm với Assistant Core.',
                            style: Theme.of(context).textTheme.bodySmall,
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.md),
                if (draft != null) ...<Widget>[
                  Container(
                    key: const Key('pending_pairing_draft_banner'),
                    padding: const EdgeInsets.all(AegisSpacing.lg),
                    decoration: BoxDecoration(
                      color: scheme.secondaryContainer,
                      borderRadius: BorderRadius.circular(AegisRadius.md),
                      border: Border.all(
                        color: scheme.secondary.withValues(alpha: 0.35),
                      ),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Row(
                          children: <Widget>[
                            Icon(
                              Icons.link_rounded,
                              size: 20,
                              color: scheme.onSecondaryContainer,
                            ),
                            const SizedBox(width: AegisSpacing.sm),
                            Expanded(
                              child: Text(
                                'Xác nhận yêu cầu ghép nối từ liên kết',
                                style: Theme.of(context).textTheme.titleSmall
                                    ?.copyWith(
                                      color: scheme.onSecondaryContainer,
                                    ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: AegisSpacing.sm),
                        Text(
                          'Máy chủ: ${draft.baseUrl} • User: ${draft.userId}\n'
                          'Vui lòng kiểm tra kỹ địa chỉ máy chủ rồi bấm "Xác nhận & Ghép nối" bên dưới để xác nhận.',
                          style: Theme.of(context).textTheme.bodySmall
                              ?.copyWith(
                                color: scheme.onSecondaryContainer,
                              ),
                        ),
                        const SizedBox(height: AegisSpacing.md),
                        Wrap(
                          spacing: AegisSpacing.sm,
                          runSpacing: AegisSpacing.sm,
                          alignment: WrapAlignment.end,
                          children: <Widget>[
                            TextButton(
                              key: const Key('dismiss_pairing_draft_button'),
                              onPressed: busy ? null : _dismissDraft,
                              child: const Text('Bỏ qua liên kết'),
                            ),
                            FilledButton(
                              key: const Key('confirm_pairing_draft_button'),
                              onPressed: busy
                                  ? null
                                  : () => widget.controller
                                        .confirmPendingPairingDraft(),
                              child: const Text('Xác nhận & Ghép nối'),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: AegisSpacing.lg),
                ],
                if (error != null) ...<Widget>[
                  Container(
                    key: const Key('pairing_error_banner'),
                    padding: const EdgeInsets.all(AegisSpacing.md),
                    decoration: BoxDecoration(
                      color: semantic.dangerContainer,
                      borderRadius: BorderRadius.circular(AegisRadius.md),
                      border: Border.all(
                        color: semantic.danger.withValues(alpha: 0.35),
                      ),
                    ),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Icon(
                          Icons.error_outline_rounded,
                          size: 20,
                          color: semantic.onDangerContainer,
                        ),
                        const SizedBox(width: AegisSpacing.sm),
                        Expanded(
                          child: Text(
                            error,
                            style: Theme.of(context).textTheme.bodySmall
                                ?.copyWith(
                                  color: semantic.onDangerContainer,
                                  fontWeight: FontWeight.w600,
                                ),
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: AegisSpacing.lg),
                ],
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(AegisSpacing.md),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: <Widget>[
                        FilledButton.icon(
                          key: const Key('pairing_scan_qr_button'),
                          onPressed: busy
                              ? null
                              : () => widget.controller.scanAndPair(),
                          icon: busy
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : const Icon(Icons.qr_code_scanner_rounded),
                          label: const Text('Quét Mã QR Ghép nối'),
                        ),
                        const SizedBox(height: AegisSpacing.xs + 2),
                        Text(
                          'Khóa truy cập được lưu mã hóa trong kho bảo mật phần cứng của thiết bị.',
                          textAlign: TextAlign.center,
                          style: Theme.of(context).textTheme.labelSmall,
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: AegisSpacing.md),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(AegisSpacing.md),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: <Widget>[
                        Row(
                          children: <Widget>[
                            Expanded(
                              child: Text(
                                'Nhập tay dự phòng',
                                style: Theme.of(context).textTheme.titleMedium,
                              ),
                            ),
                            TextButton(
                              key: const Key('toggle_manual_mode_button'),
                              onPressed: busy
                                  ? null
                                  : () {
                                      setState(() {
                                        _useSeparateFields =
                                            !_useSeparateFields;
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
                        const SizedBox(height: AegisSpacing.sm),
                        if (!_useSeparateFields)
                          TextField(
                            key: const Key('manual_qr_or_uri_field'),
                            controller: _qrOrUriController,
                            enabled: !busy,
                            minLines: 2,
                            maxLines: 3,
                            decoration: const InputDecoration(
                              labelText:
                                  'Gói Mã QR JSON (aegis.pair.v1) hoặc aegis://pair',
                              hintText: 'aegis://pair?base_url=http://...',
                              alignLabelWithHint: true,
                            ),
                          )
                        else ...<Widget>[
                          TextField(
                            key: const Key('manual_base_url_field'),
                            controller: _baseUrlController,
                            enabled: !busy,
                            keyboardType: TextInputType.url,
                            autofillHints: const <String>[AutofillHints.url],
                            decoration: const InputDecoration(
                              labelText: 'Địa chỉ Assistant Core (http://...)',
                              hintText: 'http://127.0.0.1:8001',
                              prefixIcon: Icon(Icons.dns_outlined),
                            ),
                          ),
                          const SizedBox(height: AegisSpacing.md),
                          TextField(
                            key: const Key('manual_user_id_field'),
                            controller: _userIdController,
                            enabled: !busy,
                            autofillHints: const <String>[
                              AutofillHints.username,
                            ],
                            decoration: const InputDecoration(
                              labelText: 'Mã định danh User',
                              hintText: 'owner',
                              prefixIcon: Icon(Icons.person_outline_rounded),
                            ),
                          ),
                          const SizedBox(height: AegisSpacing.md),
                          TextField(
                            key: const Key('manual_token_field'),
                            controller: _tokenController,
                            enabled: !busy,
                            obscureText: _obscureToken,
                            autofillHints: const <String>[
                              AutofillHints.password,
                            ],
                            decoration: InputDecoration(
                              labelText: 'Khóa truy cập (Bearer Token)',
                              prefixIcon: const Icon(Icons.key_outlined),
                              suffixIcon: IconButton(
                                onPressed: () {
                                  setState(() {
                                    _obscureToken = !_obscureToken;
                                  });
                                },
                                icon: Icon(
                                  _obscureToken
                                      ? Icons.visibility_outlined
                                      : Icons.visibility_off_outlined,
                                ),
                                tooltip: _obscureToken
                                    ? 'Hiện khóa'
                                    : 'Ẩn khóa',
                              ),
                            ),
                          ),
                        ],
                        const SizedBox(height: AegisSpacing.md),
                        OutlinedButton.icon(
                          key: const Key('manual_pair_submit_button'),
                          onPressed: busy ? null : _submitManual,
                          icon: const Icon(Icons.verified_user_outlined),
                          label: const Text('Xác thực & Ghép nối'),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
