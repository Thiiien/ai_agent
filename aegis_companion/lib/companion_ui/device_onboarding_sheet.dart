import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

Future<void> showDeviceOnboardingSheet({
  required BuildContext context,
  required CompanionController controller,
}) {
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    showDragHandle: true,
    backgroundColor: Theme.of(context).colorScheme.surface,
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.vertical(
        top: Radius.circular(AegisRadius.lg),
      ),
    ),
    builder: (BuildContext sheetContext) {
      return DeviceOnboardingSheet(controller: controller);
    },
  );
}

class DeviceOnboardingSheet extends StatefulWidget {
  const DeviceOnboardingSheet({
    super.key,
    required this.controller,
  });

  final CompanionController controller;

  @override
  State<DeviceOnboardingSheet> createState() => _DeviceOnboardingSheetState();
}

class _DeviceOnboardingSheetState extends State<DeviceOnboardingSheet> {
  final TextEditingController _searchController = TextEditingController();
  String _searchQuery = '';

  String _boundStepKey = '';
  final Map<String, TextEditingController> _textControllers =
      <String, TextEditingController>{};
  final Map<String, bool> _boolValues = <String, bool>{};
  final Map<String, String?> _selectValues = <String, String?>{};
  final Set<String> _revealedPasswords = <String>{};
  Map<String, String> _localFieldErrors = const <String, String>{};
  bool _copiedExternalUrl = false;

  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_onControllerChanged);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) {
        return;
      }
      unawaited(widget.controller.loadOnboardingOptions());
      unawaited(
        widget.controller.startNearbyDeviceScan(
          duration: NearbyDeviceClassifier.defaultScanDuration,
        ),
      );
    });
  }

  @override
  void didUpdateWidget(covariant DeviceOnboardingSheet oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onControllerChanged);
      widget.controller.addListener(_onControllerChanged);
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onControllerChanged);
    unawaited(widget.controller.stopNearbyDeviceScan(notify: false));
    final OnboardingStep? pending = widget.controller.activeOnboardingStep;
    if (pending != null) {
      if (pending.stepType == 'create_entry' || pending.stepType == 'abort') {
        scheduleMicrotask(widget.controller.clearActiveOnboardingFlow);
      } else {
        unawaited(widget.controller.cancelDeviceOnboarding(notify: false));
      }
    } else if (widget.controller.isSubmittingOnboarding) {
      unawaited(widget.controller.cancelDeviceOnboarding(notify: false));
    }
    _searchController.dispose();
    _disposeFieldControllers();
    super.dispose();
  }

  void _disposeFieldControllers() {
    for (final TextEditingController c in _textControllers.values) {
      c.dispose();
    }
    _textControllers.clear();
  }

  void _onControllerChanged() {
    if (!mounted) {
      return;
    }
    _syncFormStateIfNeeded(widget.controller.activeOnboardingStep);
    setState(() {});
  }

  void _syncFormStateIfNeeded(OnboardingStep? step) {
    if (step == null || step.stepType != 'form') {
      if (_boundStepKey.isNotEmpty) {
        _boundStepKey = '';
        _disposeFieldControllers();
        _boolValues.clear();
        _selectValues.clear();
        _revealedPasswords.clear();
        _localFieldErrors = const <String, String>{};
      }
      return;
    }
    final String nextKey =
        '${step.flowId}|${step.stepId}|${step.fields.map((OnboardingField f) => '${f.name}:${f.fieldType}').join(',')}';
    if (nextKey == _boundStepKey) {
      return;
    }
    _boundStepKey = nextKey;
    _disposeFieldControllers();
    _boolValues.clear();
    _selectValues.clear();
    _revealedPasswords.clear();
    _localFieldErrors = const <String, String>{};
    _copiedExternalUrl = false;

    for (final OnboardingField field in step.fields) {
      switch (field.fieldType) {
        case 'boolean':
          final Object? def = field.defaultValue;
          _boolValues[field.name] = def is bool
              ? def
              : (def is String && def.trim().toLowerCase() == 'true');
        case 'select':
          final String? defStr = field.defaultValue?.toString().trim();
          if (defStr != null &&
              field.options.any((OnboardingSelectOption o) => o.value == defStr)) {
            _selectValues[field.name] = defStr;
          } else if (field.options.isNotEmpty) {
            _selectValues[field.name] = field.options.first.value;
          } else {
            _selectValues[field.name] = null;
          }
        default:
          final String initial = field.defaultValue != null
              ? field.defaultValue.toString()
              : '';
          _textControllers[field.name] = TextEditingController(text: initial);
      }
    }
  }

  static String _formatProtocolHint(DiscoveredNearbyDevice device) {
    switch (device.protocolHint.toLowerCase()) {
      case 'bthome':
        return 'BTHome';
      case 'matter_ble':
        return 'Matter BLE';
      case 'switchbot':
        return 'SwitchBot';
      case 'govee':
        return 'Govee';
      case 'xiaomi_mibeacon':
        return 'Xiaomi';
      case 'esphome':
        return 'ESPHome';
      case 'googlecast':
        return 'Google Cast';
      case 'hue':
        return 'Hue';
      case 'wled':
        return 'WLED';
      case 'homekit':
        return 'HomeKit';
      case 'matter':
        return 'Matter';
      case 'shelly':
        return 'Shelly';
      case 'upnp':
        return 'UPnP';
      case 'http':
        return 'HTTP';
      default:
        return device.transport == NearbyTransport.bluetooth ? 'BLE' : 'Wi-Fi';
    }
  }

  static String _radioStateLabel(String radioName, NearbyRadioState state) {
    switch (state) {
      case NearbyRadioState.scanning:
        return '$radioName: Đang quét';
      case NearbyRadioState.ready:
        return '$radioName: Sẵn sàng';
      case NearbyRadioState.permissionDenied:
        return '$radioName: Chưa cấp quyền';
      case NearbyRadioState.disabled:
        return '$radioName: Đang tắt';
      case NearbyRadioState.unavailable:
        return '$radioName: Không khả dụng';
      case NearbyRadioState.error:
        return '$radioName: Lỗi quét';
      case NearbyRadioState.idle:
        return '$radioName: Chờ';
    }
  }

  static String _formatNumericBound(num value) {
    if (value is int || value == value.truncateToDouble()) {
      return value.toInt().toString();
    }
    return value.toString();
  }

  Future<void> _submitFormStep(OnboardingStep step) async {
    final Map<String, Object?> values = <String, Object?>{};
    final Map<String, String> validationErrors = <String, String>{};

    for (final OnboardingField field in step.fields) {
      switch (field.fieldType) {
        case 'boolean':
          values[field.name] = _boolValues[field.name] ?? false;
        case 'select':
          final String? selected = _selectValues[field.name];
          if (field.required && (selected == null || selected.isEmpty)) {
            validationErrors[field.name] = 'Vui lòng chọn một giá trị.';
          } else if (selected != null && selected.isNotEmpty) {
            values[field.name] = selected;
          }
        case 'integer':
          final String raw = (_textControllers[field.name]?.text ?? '').trim();
          if (raw.isEmpty) {
            if (field.required) {
              validationErrors[field.name] = 'Vui lòng nhập số nguyên.';
            }
          } else {
            final int? parsed = int.tryParse(raw);
            if (parsed == null) {
              validationErrors[field.name] = 'Giá trị phải là số nguyên hợp lệ.';
            } else if (field.minValue != null && parsed < field.minValue!) {
              validationErrors[field.name] =
                  'Giá trị phải lớn hơn hoặc bằng ${_formatNumericBound(field.minValue!)}.';
            } else if (field.maxValue != null && parsed > field.maxValue!) {
              validationErrors[field.name] =
                  'Giá trị phải nhỏ hơn hoặc bằng ${_formatNumericBound(field.maxValue!)}.';
            } else {
              values[field.name] = parsed;
            }
          }
        case 'number':
          final String raw = (_textControllers[field.name]?.text ?? '').trim();
          if (raw.isEmpty) {
            if (field.required) {
              validationErrors[field.name] = 'Vui lòng nhập giá trị số.';
            }
          } else {
            final double? parsed = double.tryParse(raw);
            if (parsed == null || !parsed.isFinite) {
              validationErrors[field.name] = 'Giá trị phải là số hợp lệ.';
            } else if (field.minValue != null && parsed < field.minValue!) {
              validationErrors[field.name] =
                  'Giá trị phải lớn hơn hoặc bằng ${_formatNumericBound(field.minValue!)}.';
            } else if (field.maxValue != null && parsed > field.maxValue!) {
              validationErrors[field.name] =
                  'Giá trị phải nhỏ hơn hoặc bằng ${_formatNumericBound(field.maxValue!)}.';
            } else {
              values[field.name] = parsed;
            }
          }
        case 'password':
          final String raw = _textControllers[field.name]?.text ?? '';
          if (raw.isEmpty) {
            if (field.required) {
              validationErrors[field.name] = 'Trường này không được để trống.';
            }
          } else {
            values[field.name] = raw;
          }
        case 'text':
        default:
          final String raw = (_textControllers[field.name]?.text ?? '').trim();
          if (raw.isEmpty) {
            if (field.required) {
              validationErrors[field.name] = 'Trường này không được để trống.';
            }
          } else {
            values[field.name] = raw;
          }
      }
    }

    if (validationErrors.isNotEmpty) {
      setState(() {
        _localFieldErrors = validationErrors;
      });
      return;
    }

    setState(() {
      _localFieldErrors = const <String, String>{};
    });
    await widget.controller.submitDeviceOnboardingStep(userInput: values);
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final OnboardingStep? activeStep = controller.activeOnboardingStep;
    _syncFormStateIfNeeded(activeStep);

    final double bottomInset = MediaQuery.viewInsetsOf(context).bottom;
    final double maxHeight = MediaQuery.sizeOf(context).height * 0.9;

    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: maxHeight),
      child: Padding(
        padding: EdgeInsets.only(bottom: bottomInset),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            _buildHeader(context, activeStep),
            const Divider(height: 1),
            Flexible(
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(
                  AegisSpacing.lg,
                  AegisSpacing.md,
                  AegisSpacing.lg,
                  AegisSpacing.xl,
                ),
                child: activeStep == null
                    ? _buildDiscoveryContent(context, controller)
                    : _buildActiveFlowContent(context, controller, activeStep),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildHeader(BuildContext context, OnboardingStep? activeStep) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final bool inFlow = activeStep != null;
    final String title = inFlow
        ? (activeStep.title.isNotEmpty
              ? activeStep.title
              : 'Thiết lập ${activeStep.handler}')
        : 'Quét & Thêm thiết bị';

    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AegisSpacing.lg,
        0,
        AegisSpacing.sm,
        AegisSpacing.sm,
      ),
      child: Row(
        children: <Widget>[
          if (inFlow &&
              activeStep.stepType != 'create_entry' &&
              activeStep.stepType != 'abort')
            IconButton(
              key: const Key('onboarding_back_button'),
              tooltip: 'Quay lại',
              onPressed: widget.controller.isSubmittingOnboarding
                  ? null
                  : () => unawaited(widget.controller.cancelDeviceOnboarding()),
              icon: const Icon(Icons.arrow_back_rounded),
            )
          else
            Container(
              width: 36,
              height: 36,
              decoration: BoxDecoration(
                color: scheme.primaryContainer,
                borderRadius: BorderRadius.circular(AegisRadius.sm),
              ),
              child: Icon(
                Icons.radar_rounded,
                size: 20,
                color: scheme.onPrimaryContainer,
              ),
            ),
          const SizedBox(width: AegisSpacing.md),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(context).textTheme.titleMedium?.copyWith(
                    fontWeight: FontWeight.w700,
                  ),
                ),
                Text(
                  inFlow
                      ? '${widget.controller.activeOnboardingBridgeName ?? widget.controller.activeOnboardingBridgeId ?? ""} • ${activeStep.handler}'
                      : 'Phát hiện Wi-Fi cục bộ, Bluetooth LE và danh mục Cầu nối',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(context).textTheme.labelSmall,
                ),
              ],
            ),
          ),
          IconButton(
            key: const Key('onboarding_close_button'),
            tooltip: 'Đóng',
            onPressed: () => Navigator.of(context).pop(),
            icon: const Icon(Icons.close_rounded),
          ),
        ],
      ),
    );
  }

  Widget _buildDiscoveryContent(
    BuildContext context,
    CompanionController controller,
  ) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final NearbyRadioStatus radio = controller.nearbyRadioStatus;

    final List<DiscoveredNearbyDevice> sortedNearby =
        List<DiscoveredNearbyDevice>.from(controller.nearbyDevices)
          ..sort((DiscoveredNearbyDevice a, DiscoveredNearbyDevice b) {
            final bool aMatched =
                controller.matchForNearbyDevice(a.id)?.matched == true;
            final bool bMatched =
                controller.matchForNearbyDevice(b.id)?.matched == true;
            if (aMatched != bMatched) {
              return aMatched ? -1 : 1;
            }
            if (a.transport != b.transport) {
              return a.transport == NearbyTransport.wifi ? -1 : 1;
            }
            return a.displayName.toLowerCase().compareTo(
              b.displayName.toLowerCase(),
            );
          });

    final List<OnboardingOption> discoveredOptions = controller
        .onboardingOptions
        .where((OnboardingOption o) => o.source == 'discovered')
        .toList(growable: false);
    final String query = _searchQuery.trim().toLowerCase();
    final List<OnboardingOption> manualOptions = controller.onboardingOptions
        .where((OnboardingOption o) => o.source != 'discovered')
        .where((OnboardingOption o) {
          if (query.isEmpty) {
            return true;
          }
          return o.label.toLowerCase().contains(query) ||
              o.handler.toLowerCase().contains(query) ||
              o.description.toLowerCase().contains(query) ||
              o.bridgeName.toLowerCase().contains(query);
        })
        .toList(growable: false);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _buildScanStatusCard(context, controller, radio),
        if (controller.onboardingError != null) ...<Widget>[
          const SizedBox(height: AegisSpacing.md),
          _ErrorBanner(message: controller.onboardingError!),
        ],
        const SizedBox(height: AegisSpacing.lg),
        AegisSectionHeader(
          title: 'Thiết bị quét được xung quanh',
          icon: Icons.wifi_tethering_rounded,
          count: sortedNearby.length,
        ),
        const SizedBox(height: AegisSpacing.sm),
        if (sortedNearby.isEmpty)
          Card(
            child: Padding(
              padding: const EdgeInsets.all(AegisSpacing.md),
              child: Text(
                controller.isScanningNearby
                    ? 'Đang quét thiết bị Wi-Fi cục bộ và Bluetooth LE xung quanh...'
                    : 'Chưa phát hiện thiết bị mới qua Wi-Fi/BLE trong lượt quét này. Bấm "Quét lại" hoặc chọn thêm thủ công bên dưới.',
                style: Theme.of(context).textTheme.bodySmall?.copyWith(
                  color: semantic.mutedText,
                ),
              ),
            ),
          )
        else
          for (final DiscoveredNearbyDevice device in sortedNearby) ...<Widget>[
            _NearbyCandidateCard(
              device: device,
              match: controller.matchForNearbyDevice(device.id),
              protocolLabel: _formatProtocolHint(device),
              isSubmitting: controller.isSubmittingOnboarding,
              onConnect: (OnboardingCandidateMatch match) {
                unawaited(
                  controller.startDeviceOnboarding(
                    bridgeId: match.bridgeId!,
                    handler: match.handler!,
                    bridgeName: match.bridgeName,
                    discoveryData: device.toMatchCandidateJson(),
                  ),
                );
              },
            ),
            const SizedBox(height: AegisSpacing.sm),
          ],
        const SizedBox(height: AegisSpacing.lg),
        AegisSectionHeader(
          title: 'Đề xuất từ Cầu nối & Thêm thủ công',
          icon: Icons.extension_outlined,
          count: controller.onboardingOptions.length,
        ),
        const SizedBox(height: AegisSpacing.sm),
        if (controller.isLoadingOnboardingOptions)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: AegisSpacing.md),
            child: Center(
              child: SizedBox(
                width: 24,
                height: 24,
                child: CircularProgressIndicator(strokeWidth: 2.5),
              ),
            ),
          ),
        if (discoveredOptions.isNotEmpty) ...<Widget>[
          for (final OnboardingOption option in discoveredOptions) ...<Widget>[
            Card(
              key: Key(
                'onboarding_discovered_card_${option.bridgeId}_${option.handler}',
              ),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AegisRadius.md),
                side: BorderSide(
                  color: scheme.primary.withValues(alpha: 0.45),
                  width: 1.2,
                ),
              ),
              child: Padding(
                padding: const EdgeInsets.all(AegisSpacing.md),
                child: Row(
                  children: <Widget>[
                    Container(
                      width: 40,
                      height: 40,
                      decoration: BoxDecoration(
                        color: scheme.primaryContainer,
                        borderRadius: BorderRadius.circular(AegisRadius.sm),
                      ),
                      child: Icon(
                        Icons.auto_awesome_rounded,
                        size: 20,
                        color: scheme.onPrimaryContainer,
                      ),
                    ),
                    const SizedBox(width: AegisSpacing.md),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          Text(
                            option.label,
                            style: Theme.of(context).textTheme.titleSmall
                                ?.copyWith(fontWeight: FontWeight.w700),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            option.host != null
                                ? '${option.bridgeName} • ${option.host}'
                                : option.bridgeName,
                            style: Theme.of(context).textTheme.labelSmall,
                          ),
                          if (option.description.isNotEmpty) ...<Widget>[
                            const SizedBox(height: 2),
                            Text(
                              option.description,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.bodySmall,
                            ),
                          ],
                        ],
                      ),
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                    FilledButton(
                      key: Key(
                        'onboarding_connect_discovered_${option.bridgeId}_${option.handler}',
                      ),
                      onPressed: controller.isSubmittingOnboarding
                          ? null
                          : () => unawaited(
                              controller.startDeviceOnboarding(
                                bridgeId: option.bridgeId,
                                handler: option.handler,
                                flowId: option.flowId,
                                bridgeName: option.bridgeName,
                                discoveryData: <String, Object?>{
                                  if (option.host != null) 'host': option.host!,
                                },
                              ),
                            ),
                      child: const Text('Kết nối'),
                    ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: AegisSpacing.sm),
          ],
          const SizedBox(height: AegisSpacing.xs),
        ],
        TextField(
          key: const Key('onboarding_search_field'),
          controller: _searchController,
          decoration: InputDecoration(
            hintText: 'Tìm tích hợp hoặc thiết bị...',
            prefixIcon: const Icon(Icons.search_rounded),
            suffixIcon: _searchQuery.isNotEmpty
                ? IconButton(
                    tooltip: 'Xóa tìm kiếm',
                    onPressed: () {
                      _searchController.clear();
                      setState(() {
                        _searchQuery = '';
                      });
                    },
                    icon: const Icon(Icons.clear_rounded),
                  )
                : null,
          ),
          onChanged: (String value) {
            setState(() {
              _searchQuery = value;
            });
          },
        ),
        const SizedBox(height: AegisSpacing.sm),
        if (!controller.isLoadingOnboardingOptions && manualOptions.isEmpty)
          Card(
            child: Padding(
              padding: const EdgeInsets.all(AegisSpacing.md),
              child: Text(
                query.isNotEmpty
                    ? 'Không tìm thấy tích hợp phù hợp với "$query".'
                    : 'Chưa có tùy chọn thêm thiết bị thủ công từ Device Bridge.',
                style: Theme.of(context).textTheme.bodySmall?.copyWith(
                  color: semantic.mutedText,
                ),
              ),
            ),
          )
        else
          for (final OnboardingOption option in manualOptions) ...<Widget>[
            Card(
              child: InkWell(
                key: Key(
                  'onboarding_manual_option_${option.bridgeId}_${option.handler}',
                ),
                borderRadius: BorderRadius.circular(AegisRadius.md),
                onTap: controller.isSubmittingOnboarding
                    ? null
                    : () => unawaited(
                        controller.startDeviceOnboarding(
                          bridgeId: option.bridgeId,
                          handler: option.handler,
                          bridgeName: option.bridgeName,
                        ),
                      ),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(minHeight: 56),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AegisSpacing.md,
                      vertical: AegisSpacing.sm + 2,
                    ),
                    child: Row(
                      children: <Widget>[
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: <Widget>[
                              Text(
                                option.label,
                                style: Theme.of(context).textTheme.titleSmall,
                              ),
                              const SizedBox(height: 2),
                              Text(
                                option.description.isNotEmpty
                                    ? '${option.bridgeName} • ${option.description}'
                                    : option.bridgeName,
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                                style: Theme.of(context).textTheme.bodySmall,
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: AegisSpacing.sm),
                        Icon(
                          Icons.chevron_right_rounded,
                          color: semantic.mutedText,
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
            const SizedBox(height: AegisSpacing.xs + 2),
          ],
      ],
    );
  }

  Widget _buildScanStatusCard(
    BuildContext context,
    CompanionController controller,
    NearbyRadioStatus radio,
  ) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool scanning = controller.isScanningNearby;

    final List<String> notices = <String>[
      if (radio.wifiMessage.isNotEmpty) radio.wifiMessage,
      if (radio.bluetoothMessage.isNotEmpty) radio.bluetoothMessage,
      if (controller.nearbyScanError != null &&
          controller.nearbyScanError!.isNotEmpty)
        controller.nearbyScanError!,
    ];

    return Card(
      key: const Key('onboarding_scan_status_card'),
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.md),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Wrap(
                    spacing: AegisSpacing.xs + 2,
                    runSpacing: AegisSpacing.xs,
                    children: <Widget>[
                      AegisStatusPill(
                        label: _radioStateLabel('Wi-Fi', radio.wifiState),
                        icon: Icons.wifi_rounded,
                        backgroundColor: radio.wifiAvailable
                            ? semantic.successContainer
                            : semantic.warningContainer,
                        foregroundColor: radio.wifiAvailable
                            ? semantic.onSuccessContainer
                            : semantic.onWarningContainer,
                      ),
                      AegisStatusPill(
                        label: _radioStateLabel('BLE', radio.bluetoothState),
                        icon: Icons.bluetooth_rounded,
                        backgroundColor: radio.bluetoothAvailable
                            ? scheme.secondaryContainer
                            : semantic.warningContainer,
                        foregroundColor: radio.bluetoothAvailable
                            ? scheme.onSecondaryContainer
                            : semantic.onWarningContainer,
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: AegisSpacing.sm),
                OutlinedButton.icon(
                  key: const Key('onboarding_rescan_button'),
                  onPressed: () {
                    unawaited(
                      controller.startNearbyDeviceScan(
                        duration: NearbyDeviceClassifier.defaultScanDuration,
                      ),
                    );
                  },
                  icon: const Icon(Icons.refresh_rounded, size: 18),
                  label: const Text('Quét lại'),
                ),
              ],
            ),
            if (scanning) ...<Widget>[
              const SizedBox(height: AegisSpacing.sm),
              const LinearProgressIndicator(
                key: Key('onboarding_scan_progress'),
              ),
            ],
            if (notices.isNotEmpty) ...<Widget>[
              const SizedBox(height: AegisSpacing.sm),
              for (final String note in notices)
                Text(
                  note,
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: semantic.onWarningContainer,
                  ),
                ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildActiveFlowContent(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
  ) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final String? baseError = step.errors['base'];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        if (step.description.isNotEmpty) ...<Widget>[
          Text(
            step.description,
            style: Theme.of(context).textTheme.bodyMedium,
          ),
          const SizedBox(height: AegisSpacing.md),
        ],
        if (controller.onboardingError != null) ...<Widget>[
          _ErrorBanner(message: controller.onboardingError!),
          const SizedBox(height: AegisSpacing.md),
        ],
        if (baseError != null && baseError.isNotEmpty) ...<Widget>[
          _ErrorBanner(
            bannerKey: const Key('onboarding_base_error'),
            message: baseError,
          ),
          const SizedBox(height: AegisSpacing.md),
        ],
        if (step.stepType == 'form')
          _buildFormStep(context, controller, step)
        else if (step.stepType == 'menu')
          _buildMenuStep(context, controller, step)
        else if (step.stepType == 'external')
          _buildExternalStep(context, controller, step, scheme, semantic)
        else if (step.stepType == 'create_entry')
          _buildCreateEntryStep(context, controller, step, semantic)
        else
          _buildAbortStep(context, controller, step, semantic),
      ],
    );
  }

  Widget _buildFormStep(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
  ) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        for (final OnboardingField field in step.fields) ...<Widget>[
          _buildDynamicField(context, step, field),
          const SizedBox(height: AegisSpacing.md),
        ],
        const SizedBox(height: AegisSpacing.xs),
        Row(
          children: <Widget>[
            Expanded(
              child: OutlinedButton(
                key: const Key('onboarding_cancel_button'),
                onPressed: controller.isSubmittingOnboarding
                    ? null
                    : () => unawaited(controller.cancelDeviceOnboarding()),
                child: const Text('Hủy'),
              ),
            ),
            const SizedBox(width: AegisSpacing.md),
            Expanded(
              flex: 2,
              child: FilledButton(
                key: const Key('onboarding_submit_button'),
                onPressed: controller.isSubmittingOnboarding
                    ? null
                    : () => unawaited(_submitFormStep(step)),
                child: controller.isSubmittingOnboarding
                    ? const SizedBox(
                        width: 18,
                        height: 18,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Text('Tiếp tục'),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildDynamicField(
    BuildContext context,
    OnboardingStep step,
    OnboardingField field,
  ) {
    final String label = field.required ? '${field.label} *' : field.label;
    final String? fieldError =
        _localFieldErrors[field.name] ?? step.errors[field.name];

    switch (field.fieldType) {
      case 'boolean':
        return Card(
          child: SwitchListTile(
            key: Key('onboarding_field_${field.name}'),
            title: Text(field.label),
            subtitle: field.description.isNotEmpty
                ? Text(field.description)
                : null,
            value: _boolValues[field.name] ?? false,
            onChanged: (bool next) {
              setState(() {
                _boolValues[field.name] = next;
              });
            },
          ),
        );
      case 'select':
        final String? current = _selectValues[field.name];
        return DropdownButtonFormField<String>(
          key: Key('onboarding_field_${step.stepId}_${field.name}'),
          initialValue: current,
          decoration: InputDecoration(
            labelText: label,
            helperText: field.description.isNotEmpty ? field.description : null,
            errorText: fieldError,
          ),
          items: field.options
              .map(
                (OnboardingSelectOption opt) => DropdownMenuItem<String>(
                  value: opt.value,
                  child: Text(opt.label),
                ),
              )
              .toList(growable: false),
          onChanged: (String? next) {
            setState(() {
              _selectValues[field.name] = next;
              if (_localFieldErrors.containsKey(field.name)) {
                final Map<String, String> copy = Map<String, String>.from(
                  _localFieldErrors,
                )..remove(field.name);
                _localFieldErrors = copy;
              }
            });
          },
        );
      case 'password':
        final bool obscured = !_revealedPasswords.contains(field.name);
        return TextFormField(
          key: Key('onboarding_field_${field.name}'),
          controller: _textControllers[field.name],
          obscureText: obscured,
          decoration: InputDecoration(
            labelText: label,
            helperText: field.description.isNotEmpty ? field.description : null,
            errorText: fieldError,
            suffixIcon: IconButton(
              key: Key('onboarding_toggle_obscure_${field.name}'),
              tooltip: obscured ? 'Hiện mật khẩu' : 'Ẩn mật khẩu',
              onPressed: () {
                setState(() {
                  if (!_revealedPasswords.remove(field.name)) {
                    _revealedPasswords.add(field.name);
                  }
                });
              },
              icon: Icon(
                obscured
                    ? Icons.visibility_outlined
                    : Icons.visibility_off_outlined,
              ),
            ),
          ),
        );
      case 'integer':
      case 'number':
        return TextFormField(
          key: Key('onboarding_field_${field.name}'),
          controller: _textControllers[field.name],
          keyboardType: field.fieldType == 'integer'
              ? TextInputType.number
              : const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(
            labelText: label,
            helperText: field.description.isNotEmpty ? field.description : null,
            errorText: fieldError,
          ),
        );
      case 'text':
      default:
        return TextFormField(
          key: Key('onboarding_field_${field.name}'),
          controller: _textControllers[field.name],
          decoration: InputDecoration(
            labelText: label,
            helperText: field.description.isNotEmpty ? field.description : null,
            errorText: fieldError,
          ),
        );
    }
  }

  Widget _buildMenuStep(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
  ) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        for (final OnboardingMenuOption option in step.menuOptions) ...<Widget>[
          Card(
            child: InkWell(
              key: Key('onboarding_menu_option_${option.id}'),
              borderRadius: BorderRadius.circular(AegisRadius.md),
              onTap: controller.isSubmittingOnboarding
                  ? null
                  : () => unawaited(
                      controller.submitDeviceOnboardingStep(
                        nextStepId: option.id,
                      ),
                    ),
              child: ConstrainedBox(
                constraints: const BoxConstraints(minHeight: 56),
                child: Padding(
                  padding: const EdgeInsets.all(AegisSpacing.md),
                  child: Row(
                    children: <Widget>[
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: <Widget>[
                            Text(
                              option.label,
                              style: Theme.of(context).textTheme.titleSmall,
                            ),
                            if (option.description.isNotEmpty) ...<Widget>[
                              const SizedBox(height: 2),
                              Text(
                                option.description,
                                style: Theme.of(context).textTheme.bodySmall,
                              ),
                            ],
                          ],
                        ),
                      ),
                      const SizedBox(width: AegisSpacing.sm),
                      Icon(
                        Icons.chevron_right_rounded,
                        color: semantic.mutedText,
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
          const SizedBox(height: AegisSpacing.sm),
        ],
        const SizedBox(height: AegisSpacing.sm),
        OutlinedButton(
          key: const Key('onboarding_cancel_button'),
          onPressed: controller.isSubmittingOnboarding
              ? null
              : () => unawaited(controller.cancelDeviceOnboarding()),
          child: const Text('Hủy'),
        ),
      ],
    );
  }

  Widget _buildExternalStep(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
    ColorScheme scheme,
    AegisSemanticColors semantic,
  ) {
    final String url = step.externalUrl ?? '';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Card(
          color: scheme.secondaryContainer,
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.md),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Icon(
                      Icons.open_in_browser_rounded,
                      color: scheme.onSecondaryContainer,
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(
                      child: Text(
                        'Yêu cầu xác thực trên trình duyệt',
                        style: Theme.of(context).textTheme.titleSmall?.copyWith(
                          color: scheme.onSecondaryContainer,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.sm),
                Text(
                  'Tích hợp này cần đăng nhập OAuth trên trình duyệt web. Hãy sao chép liên kết dưới đây, mở trên trình duyệt để hoàn tất ủy quyền, sau đó quay lại đây và nhấn "Tiếp tục".',
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: scheme.onSecondaryContainer,
                  ),
                ),
              ],
            ),
          ),
        ),
        if (url.isNotEmpty) ...<Widget>[
          const SizedBox(height: AegisSpacing.md),
          Container(
            padding: const EdgeInsets.all(AegisSpacing.md),
            decoration: BoxDecoration(
              color: scheme.surfaceContainerLow,
              borderRadius: BorderRadius.circular(AegisRadius.md),
              border: Border.all(color: semantic.cardBorder),
            ),
            child: SelectableText(
              url,
              key: const Key('onboarding_external_url'),
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                color: scheme.onSurface,
              ),
            ),
          ),
          const SizedBox(height: AegisSpacing.sm),
          OutlinedButton.icon(
            key: const Key('onboarding_copy_url_button'),
            onPressed: () {
              unawaited(Clipboard.setData(ClipboardData(text: url)));
              setState(() {
                _copiedExternalUrl = true;
              });
            },
            icon: Icon(
              _copiedExternalUrl ? Icons.check_rounded : Icons.copy_rounded,
              size: 18,
            ),
            label: Text(
              _copiedExternalUrl
                  ? 'Đã sao chép liên kết'
                  : 'Sao chép liên kết xác thực',
            ),
          ),
        ],
        const SizedBox(height: AegisSpacing.lg),
        Row(
          children: <Widget>[
            Expanded(
              child: OutlinedButton(
                key: const Key('onboarding_cancel_button'),
                onPressed: controller.isSubmittingOnboarding
                    ? null
                    : () => unawaited(controller.cancelDeviceOnboarding()),
                child: const Text('Hủy'),
              ),
            ),
            const SizedBox(width: AegisSpacing.md),
            Expanded(
              flex: 2,
              child: FilledButton(
                key: const Key('onboarding_external_continue_button'),
                onPressed: controller.isSubmittingOnboarding
                    ? null
                    : () => unawaited(controller.submitDeviceOnboardingStep()),
                child: const Text('Tiếp tục'),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _buildCreateEntryStep(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
    AegisSemanticColors semantic,
  ) {
    final String summaryTitle = (step.entryTitle != null &&
            step.entryTitle!.isNotEmpty)
        ? step.entryTitle!
        : (step.title.isNotEmpty ? step.title : 'Thiết bị đã được kết nối');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Card(
          key: const Key('onboarding_success_card'),
          color: semantic.successContainer,
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Icon(
                      Icons.check_circle_rounded,
                      size: 26,
                      color: semantic.onSuccessContainer,
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(
                      child: Text(
                        'Đã thêm thiết bị thành công',
                        style: Theme.of(context).textTheme.titleMedium
                            ?.copyWith(
                              color: semantic.onSuccessContainer,
                              fontWeight: FontWeight.w700,
                            ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.sm),
                Text(
                  summaryTitle,
                  style: Theme.of(context).textTheme.bodyLarge?.copyWith(
                    color: semantic.onSuccessContainer,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                if (step.syncedDevicesCount != null) ...<Widget>[
                  const SizedBox(height: AegisSpacing.xs),
                  Text(
                    'Đã đồng bộ ${step.syncedDevicesCount} thiết bị kết nối lên Trang chủ.',
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                      color: semantic.onSuccessContainer,
                    ),
                  ),
                ],
              ],
            ),
          ),
        ),
        const SizedBox(height: AegisSpacing.lg),
        FilledButton(
          key: const Key('onboarding_done_button'),
          onPressed: () {
            controller.clearActiveOnboardingFlow();
            Navigator.of(context).pop();
          },
          child: const Text('Hoàn tất'),
        ),
      ],
    );
  }

  Widget _buildAbortStep(
    BuildContext context,
    CompanionController controller,
    OnboardingStep step,
    AegisSemanticColors semantic,
  ) {
    final String reason = (step.reason != null && step.reason!.isNotEmpty)
        ? step.reason!
        : (step.description.isNotEmpty
              ? step.description
              : 'Quy trình kết nối thiết bị đã bị dừng bởi Cầu nối.');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Card(
          key: const Key('onboarding_abort_card'),
          color: semantic.warningContainer,
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Icon(
                      Icons.info_outline_rounded,
                      color: semantic.onWarningContainer,
                    ),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(
                      child: Text(
                        'Không thể hoàn tất thiết lập',
                        style: Theme.of(context).textTheme.titleSmall?.copyWith(
                          color: semantic.onWarningContainer,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.sm),
                Text(
                  reason,
                  style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                    color: semantic.onWarningContainer,
                  ),
                ),
              ],
            ),
          ),
        ),
        const SizedBox(height: AegisSpacing.lg),
        Row(
          children: <Widget>[
            Expanded(
              child: OutlinedButton(
                key: const Key('onboarding_abort_back_button'),
                onPressed: controller.clearActiveOnboardingFlow,
                child: const Text('Quay lại danh sách'),
              ),
            ),
            const SizedBox(width: AegisSpacing.md),
            Expanded(
              child: FilledButton(
                key: const Key('onboarding_abort_close_button'),
                onPressed: () {
                  controller.clearActiveOnboardingFlow();
                  Navigator.of(context).pop();
                },
                child: const Text('Đóng'),
              ),
            ),
          ],
        ),
      ],
    );
  }
}

class _NearbyCandidateCard extends StatelessWidget {
  const _NearbyCandidateCard({
    required this.device,
    required this.match,
    required this.protocolLabel,
    required this.isSubmitting,
    required this.onConnect,
  });

  final DiscoveredNearbyDevice device;
  final OnboardingCandidateMatch? match;
  final String protocolLabel;
  final bool isSubmitting;
  final void Function(OnboardingCandidateMatch match) onConnect;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isBle = device.transport == NearbyTransport.bluetooth;
    final bool isMatched =
        match != null &&
        match!.matched &&
        match!.bridgeId != null &&
        match!.handler != null;

    final String title = device.displayName.isNotEmpty
        ? device.displayName
        : (device.host ?? device.id);

    final List<String> details = <String>[
      if (isBle && device.rssi != null) '${device.rssi} dBm',
      if (!isBle && device.host != null)
        device.port != null ? '${device.host}:${device.port}' : device.host!,
      protocolLabel,
      if (!isBle && device.serviceType != null && device.serviceType!.isNotEmpty)
        device.serviceType!,
    ];

    return Card(
      key: Key('onboarding_candidate_card_${device.id}'),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.md),
        side: BorderSide(
          color: isMatched
              ? scheme.primary.withValues(alpha: 0.5)
              : semantic.cardBorder,
          width: isMatched ? 1.2 : 1,
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.md),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Container(
                  width: 40,
                  height: 40,
                  decoration: BoxDecoration(
                    color: isMatched
                        ? scheme.primaryContainer
                        : scheme.surfaceContainerLow,
                    borderRadius: BorderRadius.circular(AegisRadius.sm),
                  ),
                  child: Icon(
                    isBle ? Icons.bluetooth_rounded : Icons.wifi_rounded,
                    size: 20,
                    color: isMatched
                        ? scheme.onPrimaryContainer
                        : semantic.mutedText,
                  ),
                ),
                const SizedBox(width: AegisSpacing.md),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Row(
                        children: <Widget>[
                          Expanded(
                            child: Text(
                              title,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.titleSmall
                                  ?.copyWith(fontWeight: FontWeight.w700),
                            ),
                          ),
                          const SizedBox(width: AegisSpacing.xs),
                          AegisStatusPill(
                            label: isBle ? 'Bluetooth' : 'Wi-Fi',
                            backgroundColor: isBle
                                ? scheme.secondaryContainer
                                : scheme.primaryContainer,
                            foregroundColor: isBle
                                ? scheme.onSecondaryContainer
                                : scheme.onPrimaryContainer,
                          ),
                        ],
                      ),
                      if (details.isNotEmpty) ...<Widget>[
                        const SizedBox(height: 4),
                        Text(
                          details.join(' • '),
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ],
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: AegisSpacing.sm),
            if (isMatched)
              Row(
                children: <Widget>[
                  Expanded(
                    child: Text(
                      'Cầu nối: ${match!.bridgeName ?? match!.bridgeId} • ${match!.label ?? match!.handler}',
                      style: Theme.of(context).textTheme.labelSmall?.copyWith(
                        color: scheme.primary,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                  const SizedBox(width: AegisSpacing.sm),
                  FilledButton(
                    key: Key('onboarding_connect_candidate_${device.id}'),
                    onPressed: isSubmitting ? null : () => onConnect(match!),
                    child: const Text('Kết nối'),
                  ),
                ],
              )
            else
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(AegisSpacing.sm),
                decoration: BoxDecoration(
                  color: scheme.surfaceContainerLow,
                  borderRadius: BorderRadius.circular(AegisRadius.sm),
                ),
                child: Text(
                  isBle
                      ? 'Cần máy chủ cầu nối có Bluetooth / Bluetooth Proxy hoặc thiết lập qua Wi-Fi (hoặc gắn thêm Device Bridge hỗ trợ Bluetooth LE phù hợp).'
                      : 'Chưa khớp tự động với Device Bridge nào — hãy tìm và thêm thủ công ở danh mục bên dưới.',
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: semantic.mutedText,
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _ErrorBanner extends StatelessWidget {
  const _ErrorBanner({
    this.bannerKey,
    required this.message,
  });

  final Key? bannerKey;
  final String message;

  @override
  Widget build(BuildContext context) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    return Container(
      key: bannerKey,
      padding: const EdgeInsets.all(AegisSpacing.md),
      decoration: BoxDecoration(
        color: semantic.dangerContainer,
        borderRadius: BorderRadius.circular(AegisRadius.md),
      ),
      child: Row(
        children: <Widget>[
          Icon(
            Icons.error_outline_rounded,
            size: 18,
            color: semantic.onDangerContainer,
          ),
          const SizedBox(width: AegisSpacing.sm),
          Expanded(
            child: Text(
              message,
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                color: semantic.onDangerContainer,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
