import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:flutter/material.dart';

Future<void> showConnectedDeviceDetailSheet({
  required BuildContext context,
  required CompanionController controller,
  required ConnectedDevice initialDevice,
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
      return ConnectedDeviceDetailSheet(
        controller: controller,
        initialDevice: initialDevice,
      );
    },
  );
}

class ConnectedDeviceDetailSheet extends StatefulWidget {
  const ConnectedDeviceDetailSheet({
    super.key,
    required this.controller,
    required this.initialDevice,
  });

  final CompanionController controller;
  final ConnectedDevice initialDevice;

  @override
  State<ConnectedDeviceDetailSheet> createState() =>
      _ConnectedDeviceDetailSheetState();
}

class _ConnectedDeviceDetailSheetState
    extends State<ConnectedDeviceDetailSheet> {
  static const List<(String code, String label)> _weekdayOptions =
      <(String, String)>[
        ('mon', 'T2'),
        ('tue', 'T3'),
        ('wed', 'T4'),
        ('thu', 'T5'),
        ('fri', 'T6'),
        ('sat', 'T7'),
        ('sun', 'CN'),
      ];

  static final RegExp _timePattern = RegExp(r'^([01]?\d|2[0-3]):([0-5]\d)$');

  double? _sliderDraft;

  bool _showCreateForm = false;
  late final TextEditingController _timeController;
  late final TextEditingController _labelController;
  String _repeatMode = 'once';
  final Set<String> _selectedWeekdays = <String>{};
  String _toggleAction = 'turn_on';
  late double _scheduleSliderValue;
  bool _isSubmittingSchedule = false;
  String? _formError;

  @override
  void initState() {
    super.initState();
    _timeController = TextEditingController(text: '07:30');
    _labelController = TextEditingController();
    _scheduleSliderValue = widget.initialDevice.sliderValue;
    widget.controller.addListener(_onControllerChanged);
    if (widget.initialDevice.controlType != 'sensor' &&
        widget.initialDevice.supportsSchedules) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) {
          unawaited(widget.controller.loadDeviceSchedules(widget.initialDevice));
        }
      });
    }
  }

  @override
  void didUpdateWidget(covariant ConnectedDeviceDetailSheet oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onControllerChanged);
      widget.controller.addListener(_onControllerChanged);
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onControllerChanged);
    _timeController.dispose();
    _labelController.dispose();
    super.dispose();
  }

  void _onControllerChanged() {
    if (mounted) {
      setState(() {});
    }
  }

  ConnectedDevice _currentDevice() {
    for (final ConnectedDevice item in widget.controller.connectedDevices) {
      if (item.deviceId == widget.initialDevice.deviceId) {
        return item;
      }
    }
    return widget.initialDevice;
  }

  IconData _deviceIcon(ConnectedDevice device) {
    final String id = '${device.deviceId} ${device.externalId}'.toLowerCase();
    if (id.contains('lock.')) {
      return Icons.lock_outline_rounded;
    }
    if (id.contains('alarm_control_panel')) {
      return Icons.security_rounded;
    }
    if (id.contains('garage') || id.contains('gate')) {
      return Icons.garage_outlined;
    }
    if (id.contains('light.') || id.contains('lamp')) {
      return Icons.lightbulb_outline_rounded;
    }
    if (id.contains('climate.') ||
        id.contains('thermostat') ||
        id.contains('ac_')) {
      return Icons.thermostat_outlined;
    }
    if (id.contains('fan.')) {
      return Icons.wind_power_rounded;
    }
    if (id.contains('cover.') ||
        id.contains('curtain') ||
        id.contains('blind')) {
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

  String _friendlyToggleState(ConnectedDevice device) {
    final String s = device.state.trim().toLowerCase();
    if (s == 'locked') {
      return 'Đã khóa';
    }
    if (s == 'unlocked') {
      return 'Đã mở khóa';
    }
    return device.isToggleOn ? 'Đang bật' : 'Đang tắt';
  }

  String _formatScheduleRepeat(DeviceSchedule schedule) {
    if (schedule.repeatMode != 'weekly' || schedule.weekdays.isEmpty) {
      return 'Một lần';
    }
    final Map<String, String> labels = <String, String>{
      for (final (String code, String label) in _weekdayOptions) code: label,
    };
    final List<String> mapped = <String>[
      for (final (String code, String _) in _weekdayOptions)
        if (schedule.weekdays.contains(code)) labels[code]!,
    ];
    return mapped.isEmpty ? 'Hàng tuần' : mapped.join(', ');
  }

  String _formatScheduleAction(
    ConnectedDevice device,
    DeviceSchedule schedule,
  ) {
    switch (schedule.action) {
      case 'turn_on':
        return 'Bật';
      case 'turn_off':
        return 'Tắt';
      case 'set_value':
        final String rawVal = schedule.value?.toString() ?? '';
        if (rawVal.isEmpty) {
          return 'Đặt giá trị';
        }
        return device.unit.isNotEmpty
            ? 'Đặt $rawVal ${device.unit}'
            : 'Đặt $rawVal';
      case 'trigger':
        return 'Kích hoạt';
      default:
        return schedule.action;
    }
  }

  String? _normalizeTime(String raw) {
    final RegExpMatch? match = _timePattern.firstMatch(raw.trim());
    if (match == null) {
      return null;
    }
    final int hour = int.parse(match.group(1)!);
    final int minute = int.parse(match.group(2)!);
    return '${hour.toString().padLeft(2, '0')}:${minute.toString().padLeft(2, '0')}';
  }

  TimeOfDay _currentPickerTime() {
    final String? normalized = _normalizeTime(_timeController.text);
    if (normalized == null) {
      return const TimeOfDay(hour: 7, minute: 30);
    }
    final List<String> parts = normalized.split(':');
    return TimeOfDay(
      hour: int.parse(parts[0]),
      minute: int.parse(parts[1]),
    );
  }

  Future<void> _pickTime() async {
    final TimeOfDay? picked = await showTimePicker(
      context: context,
      initialTime: _currentPickerTime(),
    );
    if (picked == null || !mounted) {
      return;
    }
    setState(() {
      _timeController.text =
          '${picked.hour.toString().padLeft(2, '0')}:${picked.minute.toString().padLeft(2, '0')}';
      _formError = null;
    });
  }

  Future<void> _executeAction(
    ConnectedDevice device, {
    required String action,
    Object? value,
  }) async {
    final ConnectedDeviceActionResult? result = await widget.controller
        .controlConnectedDevice(device, action: action, value: value);
    if (!mounted) {
      return;
    }
    if (result != null && result.isPendingApproval) {
      Navigator.of(context).pop();
      widget.controller.selectTab(CompanionController.tabAlerts);
    }
  }

  Future<void> _submitSchedule(ConnectedDevice device) async {
    if (_isSubmittingSchedule) {
      return;
    }
    final String? normalizedTime = _normalizeTime(_timeController.text);
    if (normalizedTime == null) {
      setState(() {
        _formError =
            'Vui lòng nhập giờ hợp lệ theo định dạng HH:MM (00:00 - 23:59).';
      });
      return;
    }
    final List<String> orderedWeekdays = _repeatMode == 'weekly'
        ? <String>[
            for (final (String code, String _) in _weekdayOptions)
              if (_selectedWeekdays.contains(code)) code,
          ]
        : const <String>[];
    if (_repeatMode == 'weekly' && orderedWeekdays.isEmpty) {
      setState(() {
        _formError = 'Vui lòng chọn ít nhất một thứ lặp lại trong tuần.';
      });
      return;
    }

    final String action;
    final Object? value;
    switch (device.controlType) {
      case 'toggle':
        action = _toggleAction;
        value = null;
      case 'slider':
        action = 'set_value';
        final double clamped = _scheduleSliderValue.clamp(
          device.sliderMin,
          device.sliderMax,
        );
        value = device.sliderUsesIntegerSteps
            ? clamped.round()
            : double.parse(clamped.toStringAsFixed(1));
      case 'button':
      default:
        action = 'trigger';
        value = null;
    }

    setState(() {
      _isSubmittingSchedule = true;
      _formError = null;
    });
    final DeviceSchedule? created = await widget.controller
        .createDeviceSchedule(
          device,
          label: _labelController.text.trim(),
          enabled: true,
          time: normalizedTime,
          repeatMode: _repeatMode,
          weekdays: orderedWeekdays,
          action: action,
          value: value,
        );
    if (!mounted) {
      return;
    }
    setState(() {
      _isSubmittingSchedule = false;
      if (created != null) {
        _labelController.clear();
        _showCreateForm = false;
        _formError = null;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final ConnectedDevice device = _currentDevice();
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isFavorite = widget.controller.isFavoriteDevice(device.deviceId);
    final bool isHighRisk = device.riskTier == 'high';
    final bool isMediumRisk = device.riskTier == 'medium';
    final Color riskBg = isHighRisk
        ? semantic.dangerContainer
        : (isMediumRisk ? semantic.warningContainer : semantic.successContainer);
    final Color riskFg = isHighRisk
        ? semantic.onDangerContainer
        : (isMediumRisk
              ? semantic.onWarningContainer
              : semantic.onSuccessContainer);

    final double bottomInset = MediaQuery.of(context).viewInsets.bottom;

    return Padding(
      padding: EdgeInsets.only(bottom: bottomInset),
      child: SingleChildScrollView(
        key: const Key('connected_device_detail_sheet'),
        padding: const EdgeInsets.fromLTRB(
          AegisSpacing.lg,
          AegisSpacing.xs,
          AegisSpacing.lg,
          AegisSpacing.xl,
        ),
        child: AegisResponsiveBody(
          maxWidth: 640,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              // Header: Icon badge, Name, Group label, Risk Tier pill, Favorite toggle
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Container(
                    width: 48,
                    height: 48,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: isHighRisk
                          ? semantic.dangerContainer
                          : scheme.primaryContainer,
                    ),
                    child: Icon(
                      _deviceIcon(device),
                      size: 24,
                      color: isHighRisk
                          ? semantic.onDangerContainer
                          : scheme.onPrimaryContainer,
                    ),
                  ),
                  const SizedBox(width: AegisSpacing.md),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Text(
                          device.name,
                          style: Theme.of(context).textTheme.titleLarge,
                        ),
                        const SizedBox(height: AegisSpacing.xs),
                        Wrap(
                          spacing: AegisSpacing.sm,
                          runSpacing: AegisSpacing.xs,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: <Widget>[
                            Text(
                              device.groupLabel,
                              style: Theme.of(context).textTheme.bodySmall
                                  ?.copyWith(color: semantic.mutedText),
                            ),
                            AegisStatusPill(
                              label: 'RISK ${device.riskTier.toUpperCase()}',
                              icon: isHighRisk
                                  ? Icons.gpp_maybe_outlined
                                  : Icons.verified_user_outlined,
                              backgroundColor: riskBg,
                              foregroundColor: riskFg,
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                  IconButton(
                    key: const Key('detail_favorite_button'),
                    tooltip: isFavorite ? 'Bỏ Yêu thích' : 'Ghim Yêu thích',
                    onPressed: () => unawaited(
                      widget.controller.toggleFavoriteDevice(device.deviceId),
                    ),
                    icon: Icon(
                      isFavorite
                          ? Icons.star_rounded
                          : Icons.star_outline_rounded,
                      color: isFavorite ? semantic.warning : semantic.mutedText,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: AegisSpacing.lg),
              // Control Section
              _buildControlSection(context, device),
              // Device Schedule Section
              _buildScheduleSection(context, device),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildControlSection(BuildContext context, ConnectedDevice device) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    switch (device.controlType) {
      case 'toggle':
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        'Điều khiển trạng thái',
                        style: Theme.of(context).textTheme.titleSmall,
                      ),
                      const SizedBox(height: 2),
                      Text(
                        _friendlyToggleState(device),
                        style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                          color: device.isToggleOn
                              ? scheme.primary
                              : semantic.mutedText,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                  ),
                ),
                Switch(
                  key: const Key('detail_control_toggle'),
                  value: device.isToggleOn,
                  onChanged: (bool next) => unawaited(
                    _executeAction(
                      device,
                      action: next ? 'turn_on' : 'turn_off',
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
      case 'slider':
        final double min = device.sliderMin;
        final double max = device.sliderMax;
        final double current = (_sliderDraft ?? device.sliderValue).clamp(
          min,
          max,
        );
        final int? divisions =
            (device.sliderUsesIntegerSteps && (max - min).round() <= 200)
            ? (max - min).round()
            : null;
        final String formattedValue = device.sliderUsesIntegerSteps
            ? '${current.round()}'
            : current.toStringAsFixed(1);
        final String displayValue = device.unit.isNotEmpty
            ? '$formattedValue ${device.unit}'
            : formattedValue;
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Expanded(
                      child: Text(
                        'Điều chỉnh mức giá trị',
                        style: Theme.of(context).textTheme.titleSmall,
                      ),
                    ),
                    Container(
                      key: const Key('detail_control_slider_value'),
                      padding: const EdgeInsets.symmetric(
                        horizontal: AegisSpacing.md,
                        vertical: AegisSpacing.xs,
                      ),
                      decoration: BoxDecoration(
                        color: scheme.primaryContainer,
                        borderRadius: BorderRadius.circular(AegisRadius.pill),
                      ),
                      child: Text(
                        displayValue,
                        style: Theme.of(context).textTheme.labelLarge?.copyWith(
                          color: scheme.onPrimaryContainer,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.sm),
                Slider(
                  key: const Key('detail_control_slider'),
                  min: min,
                  max: max,
                  divisions: divisions,
                  value: current,
                  onChanged: (double next) {
                    setState(() {
                      _sliderDraft = next;
                    });
                  },
                  onChangeEnd: (double committed) {
                    final Object payloadVal = device.sliderUsesIntegerSteps
                        ? committed.round()
                        : double.parse(committed.toStringAsFixed(1));
                    setState(() {
                      _sliderDraft = null;
                    });
                    unawaited(
                      _executeAction(
                        device,
                        action: 'set_value',
                        value: payloadVal,
                      ),
                    );
                  },
                ),
              ],
            ),
          ),
        );
      case 'button':
        final String rawLabel =
            ((device.attributes['action_label'] as String?) ?? '').trim();
        final String actionLabel = rawLabel.isNotEmpty ? rawLabel : 'Kích hoạt';
        return Card(
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                Text(
                  'Kích hoạt tác vụ',
                  style: Theme.of(context).textTheme.titleSmall,
                ),
                const SizedBox(height: AegisSpacing.md),
                FilledButton.tonalIcon(
                  key: const Key('detail_control_button'),
                  onPressed: () => unawaited(
                    _executeAction(device, action: 'trigger'),
                  ),
                  icon: const Icon(Icons.play_arrow_rounded),
                  label: Text(actionLabel),
                ),
              ],
            ),
          ),
        );
      case 'sensor':
      default:
        return Card(
          key: const Key('detail_sensor_telemetry'),
          child: Padding(
            padding: const EdgeInsets.all(AegisSpacing.lg),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        'Thông số hiện tại',
                        style: Theme.of(context).textTheme.labelMedium
                            ?.copyWith(color: semantic.mutedText),
                      ),
                      const SizedBox(height: AegisSpacing.xs),
                      Text(
                        device.displayValue,
                        style: Theme.of(context).textTheme.headlineSmall,
                      ),
                    ],
                  ),
                ),
                AegisStatusPill(
                  label: 'Chỉ đọc',
                  icon: Icons.visibility_outlined,
                  backgroundColor: scheme.surfaceContainerLow,
                  foregroundColor: semantic.mutedText,
                ),
              ],
            ),
          ),
        );
    }
  }

  Widget _buildScheduleSection(BuildContext context, ConnectedDevice device) {
    if (device.controlType == 'sensor' || !device.supportsSchedules) {
      return const SizedBox.shrink();
    }

    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final List<DeviceSchedule> schedules = widget.controller.schedulesForDevice(
      device.deviceId,
    );
    final bool isLoading = widget.controller.isLoadingSchedules(
      device.deviceId,
    );
    final String? controllerError = widget.controller.scheduleErrorForDevice(
      device.deviceId,
    );
    final String? activeError = _formError ?? controllerError;

    if (device.riskTier == 'high') {
      return Padding(
        padding: const EdgeInsets.only(top: AegisSpacing.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Container(
              key: const Key('schedule_high_risk_blocked_notice'),
              padding: const EdgeInsets.all(AegisSpacing.lg),
              decoration: BoxDecoration(
                color: semantic.dangerContainer,
                borderRadius: BorderRadius.circular(AegisRadius.md),
                border: Border.all(
                  color: semantic.danger.withValues(alpha: 0.5),
                ),
              ),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Icon(
                    Icons.gpp_maybe_outlined,
                    size: 22,
                    color: semantic.onDangerContainer,
                  ),
                  const SizedBox(width: AegisSpacing.md),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Text(
                          'Đã khóa lịch tự chạy vì an ninh vật lý (HIGH)',
                          style: Theme.of(context).textTheme.titleSmall
                              ?.copyWith(
                                color: semantic.onDangerContainer,
                                fontWeight: FontWeight.w700,
                              ),
                        ),
                        const SizedBox(height: AegisSpacing.xs),
                        Text(
                          'Thiết bị mức Risk Tier HIGH không được phép tạo hoặc bật lịch tự chạy. Vui lòng điều khiển trực tiếp kèm phê duyệt sinh trắc học.',
                          style: Theme.of(context).textTheme.bodySmall
                              ?.copyWith(color: semantic.onDangerContainer),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            if (activeError != null) ...<Widget>[
              const SizedBox(height: AegisSpacing.sm),
              _buildErrorBanner(context, activeError),
            ],
            if (isLoading) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              const Center(
                child: Padding(
                  padding: EdgeInsets.all(AegisSpacing.md),
                  child: SizedBox(
                    width: 20,
                    height: 20,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                ),
              ),
            ] else if (schedules.isNotEmpty) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              Text(
                'Lịch cũ hiện có (chỉ cho phép xóa)',
                style: Theme.of(context).textTheme.labelMedium?.copyWith(
                  color: semantic.mutedText,
                ),
              ),
              const SizedBox(height: AegisSpacing.sm),
              for (final DeviceSchedule schedule in schedules)
                _buildScheduleCard(
                  context,
                  device,
                  schedule,
                  allowToggle: false,
                ),
            ],
          ],
        ),
      );
    }

    return Padding(
      key: const Key('device_schedule_section'),
      padding: const EdgeInsets.only(top: AegisSpacing.lg),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          AegisSectionHeader(
            title: 'Lịch chạy thiết bị',
            icon: Icons.schedule_rounded,
            count: schedules.length,
            trailing: IconButton(
              tooltip: 'Tải lại lịch',
              onPressed: isLoading
                  ? null
                  : () => unawaited(
                      widget.controller.loadDeviceSchedules(device),
                    ),
              icon: const Icon(Icons.refresh_rounded, size: 20),
            ),
          ),
          const SizedBox(height: AegisSpacing.sm),
          if (activeError != null) ...<Widget>[
            _buildErrorBanner(context, activeError),
            const SizedBox(height: AegisSpacing.sm),
          ],
          if (isLoading)
            const Center(
              child: Padding(
                padding: EdgeInsets.all(AegisSpacing.lg),
                child: SizedBox(
                  width: 24,
                  height: 24,
                  child: CircularProgressIndicator(strokeWidth: 2.5),
                ),
              ),
            )
          else if (schedules.isEmpty)
            Card(
              child: Padding(
                padding: const EdgeInsets.all(AegisSpacing.md),
                child: Text(
                  'Chưa có lịch chạy nào cho thiết bị này.',
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: semantic.mutedText,
                  ),
                ),
              ),
            )
          else
            Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                for (final DeviceSchedule schedule in schedules)
                  _buildScheduleCard(
                    context,
                    device,
                    schedule,
                    allowToggle: true,
                  ),
              ],
            ),
          const SizedBox(height: AegisSpacing.md),
          OutlinedButton.icon(
            key: const Key('schedule_add_toggle_button'),
            onPressed: () {
              setState(() {
                _showCreateForm = !_showCreateForm;
                _formError = null;
                if (_showCreateForm && device.controlType == 'slider') {
                  _scheduleSliderValue = device.sliderValue;
                }
              });
            },
            icon: Icon(
              _showCreateForm ? Icons.close_rounded : Icons.add_alarm_rounded,
            ),
            label: Text(_showCreateForm ? 'Đóng biểu mẫu' : 'Thêm lịch hẹn'),
          ),
          if (_showCreateForm) ...<Widget>[
            const SizedBox(height: AegisSpacing.md),
            _buildCreateScheduleForm(context, device),
          ],
        ],
      ),
    );
  }

  Widget _buildErrorBanner(BuildContext context, String message) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    return Container(
      key: const Key('schedule_error_banner'),
      padding: const EdgeInsets.all(AegisSpacing.md),
      decoration: BoxDecoration(
        color: semantic.dangerContainer,
        borderRadius: BorderRadius.circular(AegisRadius.sm),
        border: Border.all(color: semantic.danger.withValues(alpha: 0.4)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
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

  Widget _buildScheduleCard(
    BuildContext context,
    ConnectedDevice device,
    DeviceSchedule schedule, {
    required bool allowToggle,
  }) {
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isMutating = widget.controller.isMutatingSchedule(
      schedule.scheduleId,
    );
    final String repeatSummary = _formatScheduleRepeat(schedule);
    final String actionSummary = _formatScheduleAction(device, schedule);

    return Card(
      key: Key('schedule_item_${schedule.scheduleId}'),
      margin: const EdgeInsets.only(bottom: AegisSpacing.sm),
      child: Padding(
        padding: const EdgeInsets.symmetric(
          horizontal: AegisSpacing.md,
          vertical: AegisSpacing.sm,
        ),
        child: Row(
          children: <Widget>[
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Wrap(
                    spacing: AegisSpacing.sm,
                    runSpacing: 2,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: <Widget>[
                      Text(
                        schedule.time,
                        style: Theme.of(context).textTheme.titleMedium
                            ?.copyWith(fontWeight: FontWeight.w700),
                      ),
                      if (schedule.label.trim().isNotEmpty)
                        Text(
                          schedule.label.trim(),
                          style: Theme.of(context).textTheme.bodyMedium
                              ?.copyWith(fontWeight: FontWeight.w600),
                        ),
                    ],
                  ),
                  const SizedBox(height: 2),
                  Text(
                    '$repeatSummary • $actionSummary',
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                      color: semantic.mutedText,
                    ),
                  ),
                ],
              ),
            ),
            if (allowToggle)
              Switch(
                key: Key('schedule_toggle_${schedule.scheduleId}'),
                value: schedule.enabled,
                onChanged: isMutating
                    ? null
                    : (bool next) => unawaited(
                        widget.controller.toggleDeviceScheduleEnabled(
                          device,
                          schedule,
                          next,
                        ),
                      ),
              ),
            IconButton(
              key: Key('schedule_delete_${schedule.scheduleId}'),
              tooltip: 'Xóa lịch hẹn',
              onPressed: isMutating
                  ? null
                  : () => unawaited(
                      widget.controller.deleteDeviceSchedule(
                        device,
                        schedule.scheduleId,
                      ),
                    ),
              icon: Icon(
                Icons.delete_outline_rounded,
                color: semantic.danger,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildCreateScheduleForm(
    BuildContext context,
    ConnectedDevice device,
  ) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Card(
      key: const Key('schedule_create_form'),
      color: scheme.surfaceContainerLow,
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Text(
              'Tạo lịch hẹn mới',
              style: Theme.of(context).textTheme.titleSmall,
            ),
            const SizedBox(height: AegisSpacing.md),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Expanded(
                  child: TextField(
                    key: const Key('schedule_time_input'),
                    controller: _timeController,
                    keyboardType: TextInputType.datetime,
                    decoration: const InputDecoration(
                      labelText: 'Giờ chạy (HH:MM)',
                      hintText: '07:30',
                    ),
                    onChanged: (_) {
                      if (_formError != null) {
                        setState(() {
                          _formError = null;
                        });
                      }
                    },
                  ),
                ),
                const SizedBox(width: AegisSpacing.sm),
                OutlinedButton.icon(
                  key: const Key('schedule_time_picker_button'),
                  onPressed: _pickTime,
                  icon: const Icon(Icons.access_time_rounded, size: 18),
                  label: const Text('Chọn giờ'),
                ),
              ],
            ),
            const SizedBox(height: AegisSpacing.md),
            Text(
              'Chu kỳ lặp lại',
              style: Theme.of(context).textTheme.labelMedium?.copyWith(
                color: semantic.mutedText,
              ),
            ),
            const SizedBox(height: AegisSpacing.xs),
            Wrap(
              spacing: AegisSpacing.sm,
              runSpacing: AegisSpacing.xs,
              children: <Widget>[
                ChoiceChip(
                  key: const Key('schedule_repeat_once'),
                  label: const Text('Một lần'),
                  selected: _repeatMode == 'once',
                  onSelected: (_) {
                    setState(() {
                      _repeatMode = 'once';
                      _formError = null;
                    });
                  },
                ),
                ChoiceChip(
                  key: const Key('schedule_repeat_weekly'),
                  label: const Text('Lặp theo thứ'),
                  selected: _repeatMode == 'weekly',
                  onSelected: (_) {
                    setState(() {
                      _repeatMode = 'weekly';
                      _formError = null;
                    });
                  },
                ),
              ],
            ),
            if (_repeatMode == 'weekly') ...<Widget>[
              const SizedBox(height: AegisSpacing.sm),
              Wrap(
                spacing: AegisSpacing.xs,
                runSpacing: AegisSpacing.xs,
                children: <Widget>[
                  for (final (String code, String label) in _weekdayOptions)
                    FilterChip(
                      key: Key('schedule_weekday_$code'),
                      label: Text(label),
                      selected: _selectedWeekdays.contains(code),
                      onSelected: (bool selected) {
                        setState(() {
                          if (selected) {
                            _selectedWeekdays.add(code);
                          } else {
                            _selectedWeekdays.remove(code);
                          }
                          _formError = null;
                        });
                      },
                    ),
                ],
              ),
            ],
            const SizedBox(height: AegisSpacing.md),
            _buildScheduleActionSelector(context, device),
            const SizedBox(height: AegisSpacing.md),
            TextField(
              key: const Key('schedule_label_input'),
              controller: _labelController,
              decoration: const InputDecoration(
                labelText: 'Nhãn lịch (tùy chọn)',
                hintText: 'Ví dụ: Bật đèn buổi tối',
              ),
            ),
            const SizedBox(height: AegisSpacing.md),
            FilledButton.icon(
              key: const Key('schedule_submit_button'),
              onPressed: _isSubmittingSchedule
                  ? null
                  : () => unawaited(_submitSchedule(device)),
              icon: _isSubmittingSchedule
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.check_rounded),
              label: const Text('Lưu lịch hẹn'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildScheduleActionSelector(
    BuildContext context,
    ConnectedDevice device,
  ) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    switch (device.controlType) {
      case 'toggle':
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              'Hành động',
              style: Theme.of(context).textTheme.labelMedium?.copyWith(
                color: semantic.mutedText,
              ),
            ),
            const SizedBox(height: AegisSpacing.xs),
            Wrap(
              spacing: AegisSpacing.sm,
              children: <Widget>[
                ChoiceChip(
                  key: const Key('schedule_action_turn_on'),
                  label: const Text('Bật'),
                  selected: _toggleAction == 'turn_on',
                  onSelected: (_) {
                    setState(() {
                      _toggleAction = 'turn_on';
                    });
                  },
                ),
                ChoiceChip(
                  key: const Key('schedule_action_turn_off'),
                  label: const Text('Tắt'),
                  selected: _toggleAction == 'turn_off',
                  onSelected: (_) {
                    setState(() {
                      _toggleAction = 'turn_off';
                    });
                  },
                ),
              ],
            ),
          ],
        );
      case 'slider':
        final double min = device.sliderMin;
        final double max = device.sliderMax;
        final double current = _scheduleSliderValue.clamp(min, max);
        final int? divisions =
            (device.sliderUsesIntegerSteps && (max - min).round() <= 200)
            ? (max - min).round()
            : null;
        final String formattedVal = device.sliderUsesIntegerSteps
            ? '${current.round()}'
            : current.toStringAsFixed(1);
        final String displayVal = device.unit.isNotEmpty
            ? '$formattedVal ${device.unit}'
            : formattedVal;
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    'Giá trị khi chạy lịch',
                    style: Theme.of(context).textTheme.labelMedium?.copyWith(
                      color: semantic.mutedText,
                    ),
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AegisSpacing.sm + 2,
                    vertical: 2,
                  ),
                  decoration: BoxDecoration(
                    color: scheme.primaryContainer,
                    borderRadius: BorderRadius.circular(AegisRadius.pill),
                  ),
                  child: Text(
                    displayVal,
                    style: Theme.of(context).textTheme.labelMedium?.copyWith(
                      color: scheme.onPrimaryContainer,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ],
            ),
            Slider(
              key: const Key('schedule_value_slider'),
              min: min,
              max: max,
              divisions: divisions,
              value: current,
              onChanged: (double next) {
                setState(() {
                  _scheduleSliderValue = next;
                });
              },
            ),
          ],
        );
      case 'button':
      default:
        return Row(
          children: <Widget>[
            Text(
              'Hành động:',
              style: Theme.of(context).textTheme.labelMedium?.copyWith(
                color: semantic.mutedText,
              ),
            ),
            const SizedBox(width: AegisSpacing.sm),
            AegisStatusPill(
              label: 'Kích hoạt',
              icon: Icons.play_arrow_rounded,
              backgroundColor: scheme.primaryContainer,
              foregroundColor: scheme.onPrimaryContainer,
            ),
          ],
        );
    }
  }
}
