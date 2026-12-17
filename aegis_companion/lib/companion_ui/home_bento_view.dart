import 'dart:async';
import 'dart:math' as math;

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/device_onboarding_sheet.dart';
import 'package:aegis_companion/companion_ui/device_visual_helpers.dart';
import 'package:flutter/material.dart';

class HomeBentoView extends StatefulWidget {
  const HomeBentoView({
    super.key,
    required this.controller,
    this.clock,
    this.onOpenDeviceDetail,
    this.onOpenAddDevice,
  });

  final CompanionController controller;
  final DateTime Function()? clock;
  final void Function(ConnectedDevice device)? onOpenDeviceDetail;
  final VoidCallback? onOpenAddDevice;

  @override
  State<HomeBentoView> createState() => _HomeBentoViewState();
}

class _HomeFilterTab {
  const _HomeFilterTab({
    required this.id,
    required this.label,
    required this.widgetKey,
  });

  final String id;
  final String label;
  final Key widgetKey;
}

class _HomeBentoViewState extends State<HomeBentoView> {
  static const String _filterFavorites = '__favorites__';
  static const String _filterAll = '__all__';
  static const String _areaPrefix = 'area:';
  static const String _categoryPrefix = 'cat:';

  String _selectedFilterId = _filterAll;

  DateTime _now() => widget.clock?.call() ?? DateTime.now();

  String _greetingForHour(int hour) {
    if (hour >= 5 && hour < 12) {
      return 'Chào buổi sáng!';
    }
    if (hour >= 12 && hour < 18) {
      return 'Chào buổi chiều!';
    }
    return 'Chào buổi tối!';
  }

  static String inferDeviceCategory(ConnectedDevice device) {
    final String domain = ((device.attributes['domain'] as String?) ?? '')
        .trim()
        .toLowerCase();
    final String sig =
        '$domain ${device.deviceId} ${device.externalId} ${device.name}'
            .toLowerCase();
    if (device.controlType == 'sensor' ||
        domain == 'sensor' ||
        domain == 'binary_sensor') {
      return 'Cảm biến';
    }
    if (domain == 'light' ||
        sig.contains('light.') ||
        sig.contains('lamp') ||
        sig.contains('đèn')) {
      return 'Đèn';
    }
    if (domain == 'climate' ||
        domain == 'fan' ||
        sig.contains('climate.') ||
        sig.contains('thermostat') ||
        sig.contains('fan.') ||
        sig.contains('ac_') ||
        sig.contains('điều hòa') ||
        sig.contains('quạt')) {
      return 'Điều hòa & Quạt';
    }
    if (domain == 'cover' ||
        sig.contains('cover.') ||
        sig.contains('curtain') ||
        sig.contains('blind') ||
        sig.contains('garage') ||
        sig.contains('gate') ||
        sig.contains('rèm') ||
        sig.contains('cổng')) {
      return 'Rèm & Cổng';
    }
    if (domain == 'lock' ||
        domain == 'alarm_control_panel' ||
        domain == 'camera' ||
        sig.contains('lock.') ||
        sig.contains('alarm') ||
        sig.contains('security') ||
        sig.contains('khóa') ||
        sig.contains('báo động')) {
      return 'An ninh';
    }
    return 'Công tắc';
  }

  static bool _isTemperatureSensor(ConnectedDevice device) {
    if (device.controlType != 'sensor') {
      return false;
    }
    final String unit = device.unit.toLowerCase();
    if (unit == '°c' || unit == '°f' || unit == 'c' || unit == 'f') {
      return true;
    }
    final String sig = '${device.deviceId} ${device.externalId} ${device.name}'
        .toLowerCase();
    return sig.contains('temp') ||
        sig.contains('nhiệt') ||
        sig.contains('nhiet');
  }

  static DateTime? _parseIsoDateOnly(String raw) {
    final String trimmed = raw.trim();
    if (trimmed.length < 10) {
      return null;
    }
    final DateTime? parsed = DateTime.tryParse(trimmed.substring(0, 10));
    if (parsed == null) {
      return null;
    }
    return DateTime(parsed.year, parsed.month, parsed.day);
  }

  List<_HomeFilterTab> _buildFilterTabs(List<ConnectedDevice> devices) {
    final List<_HomeFilterTab> tabs = <_HomeFilterTab>[
      const _HomeFilterTab(
        id: _filterFavorites,
        label: 'Yêu thích',
        widgetKey: Key('home_filter_favorites'),
      ),
      const _HomeFilterTab(
        id: _filterAll,
        label: 'Tất cả',
        widgetKey: Key('home_filter_all'),
      ),
    ];

    final Set<String> seenAreas = <String>{};
    final Set<String> unareaCategories = <String>{};
    for (final ConnectedDevice device in devices) {
      final String area = device.area.trim();
      if (area.isNotEmpty) {
        if (seenAreas.add(area)) {
          tabs.add(
            _HomeFilterTab(
              id: '$_areaPrefix$area',
              label: area,
              widgetKey: Key('home_filter_area_$area'),
            ),
          );
        }
      } else {
        unareaCategories.add(inferDeviceCategory(device));
      }
    }

    const List<String> categoryOrder = <String>[
      'Đèn',
      'Điều hòa & Quạt',
      'Rèm & Cổng',
      'Công tắc',
      'An ninh',
      'Cảm biến',
    ];
    for (final String category in categoryOrder) {
      if (unareaCategories.contains(category)) {
        tabs.add(
          _HomeFilterTab(
            id: '$_categoryPrefix$category',
            label: category,
            widgetKey: Key('home_filter_category_$category'),
          ),
        );
      }
    }
    return tabs;
  }

  List<ConnectedDevice> _applyFilter(
    List<ConnectedDevice> devices,
    String filterId,
    CompanionController controller,
  ) {
    if (filterId == _filterAll) {
      return devices;
    }
    if (filterId == _filterFavorites) {
      return devices
          .where((ConnectedDevice d) => controller.isFavoriteDevice(d.deviceId))
          .toList(growable: false);
    }
    if (filterId.startsWith(_areaPrefix)) {
      final String area = filterId.substring(_areaPrefix.length);
      return devices
          .where((ConnectedDevice d) => d.area.trim() == area)
          .toList(growable: false);
    }
    if (filterId.startsWith(_categoryPrefix)) {
      final String category = filterId.substring(_categoryPrefix.length);
      return devices
          .where(
            (ConnectedDevice d) =>
                d.area.trim().isEmpty && inferDeviceCategory(d) == category,
          )
          .toList(growable: false);
    }
    return devices;
  }

  void _handleOpenAddDevice() {
    if (widget.onOpenAddDevice != null) {
      widget.onOpenAddDevice!();
      return;
    }
    unawaited(
      showDeviceOnboardingSheet(
        context: context,
        controller: widget.controller,
      ),
    );
  }

  Future<void> _executeDeviceAction(
    ConnectedDevice device, {
    required String action,
    Object? value,
  }) async {
    final ConnectedDeviceActionResult? result = await widget.controller
        .controlConnectedDevice(device, action: action, value: value);
    if (result != null && result.isPendingApproval) {
      widget.controller.selectTab(CompanionController.tabAlerts);
    }
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final DateTime now = _now();
    final DateTime today = DateTime(now.year, now.month, now.day);
    final String userId = controller.credentials?.userId.trim() ?? '';
    final String avatarInitial = userId.isNotEmpty
        ? userId.substring(0, 1).toUpperCase()
        : 'A';

    final List<TaskItem> pendingTasks = controller.tasks
        .where((TaskItem t) => !t.isCompleted)
        .toList(growable: false);
    final List<TaskItem> overdueTasks = <TaskItem>[];
    final List<TaskItem> dueTodayTasks = <TaskItem>[];
    for (final TaskItem task in pendingTasks) {
      final DateTime? due = _parseIsoDateOnly(task.dueDate);
      if (due == null) {
        continue;
      }
      if (due.isBefore(today)) {
        overdueTasks.add(task);
      } else if (due.isAtSameMomentAs(today)) {
        dueTodayTasks.add(task);
      }
    }
    final int todayOrOverdueCount = overdueTasks.length + dueTodayTasks.length;

    final List<ConnectedDevice> allDevices = controller.connectedDevices;
    ConnectedDevice? tempSensor;
    for (final ConnectedDevice device in allDevices) {
      if (_isTemperatureSensor(device)) {
        tempSensor = device;
        break;
      }
    }

    final List<_HomeFilterTab> filterTabs = _buildFilterTabs(allDevices);
    final String activeFilterId = filterTabs.any((t) => t.id == _selectedFilterId)
        ? _selectedFilterId
        : _filterAll;
    final List<ConnectedDevice> visibleDevices = _applyFilter(
      allDevices,
      activeFilterId,
      controller,
    );

    const double maxContentWidth = 880;
    final double bottomPadding = AegisSpacing.navBarScrollClearance(context);

    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        final double viewportWidth = constraints.maxWidth;
        final double contentWidth = math.max(
          0,
          math.min(maxContentWidth, viewportWidth - AegisSpacing.lg * 2),
        );
        final double horizontalPadding = (viewportWidth - contentWidth) / 2;
        final int columns = contentWidth >= 600 ? 3 : 2;
        final double textScale =
            MediaQuery.textScalerOf(context).scale(14) / 14;
        final double mainAxisExtent =
            196 + (textScale - 1.0).clamp(0.0, 1.0) * 64;

        return RefreshIndicator(
          onRefresh: () => controller.refreshWorkspace(),
          child: CustomScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            slivers: <Widget>[
              SliverPadding(
                padding: EdgeInsets.fromLTRB(
                  horizontalPadding,
                  AegisSpacing.lg,
                  horizontalPadding,
                  allDevices.isEmpty ? bottomPadding : AegisSpacing.md,
                ),
                sliver: SliverToBoxAdapter(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: <Widget>[
                      _HomeGreetingHeader(
                        greeting: _greetingForHour(now.hour),
                        userId: userId,
                        avatarInitial: avatarInitial,
                      ),
                      const SizedBox(height: AegisSpacing.lg),
                      _HomeBriefingCard(
                        controller: controller,
                        todayOrOverdueTaskCount: todayOrOverdueCount,
                        overdueTasks: overdueTasks,
                        dueTodayTasks: dueTodayTasks,
                        openTaskCount: pendingTasks.length,
                        temperatureSensor: tempSensor,
                      ),
                      if (allDevices.isEmpty) ...<Widget>[
                        const SizedBox(height: AegisSpacing.lg),
                        _EmptyDevicesQuickActionsCard(
                          controller: controller,
                          onOpenAddDevice: _handleOpenAddDevice,
                        ),
                      ] else ...<Widget>[
                        const SizedBox(height: AegisSpacing.xl),
                        Row(
                          children: <Widget>[
                            Expanded(
                              child: SingleChildScrollView(
                                key: const Key('home_device_filter_bar'),
                                scrollDirection: Axis.horizontal,
                                child: Row(
                                  children: <Widget>[
                                    for (
                                      int i = 0;
                                      i < filterTabs.length;
                                      i++
                                    ) ...<Widget>[
                                      if (i > 0)
                                        const SizedBox(width: AegisSpacing.xs),
                                      _FilterTabButton(
                                        tab: filterTabs[i],
                                        selected:
                                            filterTabs[i].id == activeFilterId,
                                        onTap: () {
                                          setState(() {
                                            _selectedFilterId =
                                                filterTabs[i].id;
                                          });
                                        },
                                      ),
                                    ],
                                  ],
                                ),
                              ),
                            ),
                            if (controller.canOnboardDevices) ...<Widget>[
                              const SizedBox(width: AegisSpacing.sm),
                              FilledButton.tonal(
                                key: const Key('home_add_device_button'),
                                style: FilledButton.styleFrom(
                                  minimumSize: const Size(48, 48),
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: AegisSpacing.md,
                                  ),
                                ),
                                onPressed: _handleOpenAddDevice,
                                child: const Text('+ Thêm thiết bị'),
                              ),
                            ],
                          ],
                        ),
                      ],
                    ],
                  ),
                ),
              ),
              if (allDevices.isNotEmpty)
                SliverPadding(
                  key: const Key('connected_devices_section'),
                  padding: EdgeInsets.fromLTRB(
                    horizontalPadding,
                    0,
                    horizontalPadding,
                    bottomPadding,
                  ),
                  sliver: visibleDevices.isEmpty
                      ? SliverToBoxAdapter(
                          child: Card(
                            child: Padding(
                              padding: const EdgeInsets.all(AegisSpacing.lg),
                              child: Row(
                                children: <Widget>[
                                  Icon(
                                    Icons.star_outline_rounded,
                                    color: scheme.primary,
                                    size: 22,
                                  ),
                                  const SizedBox(width: AegisSpacing.md),
                                  Expanded(
                                    child: Text(
                                      activeFilterId == _filterFavorites
                                          ? 'Chưa có thiết bị Yêu thích. Nhấn giữ thẻ thiết bị hoặc chạm biểu tượng sao để ghim.'
                                          : 'Không có thiết bị nào trong mục này.',
                                      style: Theme.of(context)
                                          .textTheme
                                          .bodyMedium
                                          ?.copyWith(color: semantic.mutedText),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        )
                      : SliverGrid.builder(
                          itemCount: visibleDevices.length,
                          gridDelegate:
                              SliverGridDelegateWithFixedCrossAxisCount(
                                crossAxisCount: columns,
                                crossAxisSpacing: AegisSpacing.md,
                                mainAxisSpacing: AegisSpacing.md,
                                mainAxisExtent: mainAxisExtent,
                              ),
                          itemBuilder: (BuildContext context, int index) {
                            final ConnectedDevice device =
                                visibleDevices[index];
                            return _BentoDeviceCard(
                              device: device,
                              subtitle: device.area.trim().isNotEmpty
                                  ? device.area.trim()
                                  : inferDeviceCategory(device),
                              isFavorite: controller.isFavoriteDevice(
                                device.deviceId,
                              ),
                              onToggleFavorite: () => unawaited(
                                controller.toggleFavoriteDevice(
                                  device.deviceId,
                                ),
                              ),
                              onExecuteAction: (String action, Object? val) =>
                                  unawaited(
                                    _executeDeviceAction(
                                      device,
                                      action: action,
                                      value: val,
                                    ),
                                  ),
                              onTapBody: widget.onOpenDeviceDetail != null
                                  ? () => widget.onOpenDeviceDetail!(device)
                                  : null,
                            );
                          },
                        ),
                ),
            ],
          ),
        );
      },
    );
  }
}

class _HomeGreetingHeader extends StatelessWidget {
  const _HomeGreetingHeader({
    required this.greeting,
    required this.userId,
    required this.avatarInitial,
  });

  final String greeting;
  final String userId;
  final String avatarInitial;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Row(
      children: <Widget>[
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                greeting,
                style: Theme.of(context).textTheme.headlineSmall,
              ),
              const SizedBox(height: 2),
              Text(
                userId.isNotEmpty ? userId : 'Người dùng Aegis',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                  color: semantic.mutedText,
                  fontWeight: FontWeight.w500,
                ),
              ),
            ],
          ),
        ),
        const SizedBox(width: AegisSpacing.md),
        Container(
          width: 44,
          height: 44,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            gradient: LinearGradient(
              begin: Alignment.topLeft,
              end: Alignment.bottomRight,
              colors: <Color>[
                scheme.primaryContainer,
                scheme.secondaryContainer,
              ],
            ),
            border: Border.all(
              color: scheme.primary.withValues(alpha: 0.45),
              width: 1.4,
            ),
          ),
          alignment: Alignment.center,
          child: Text(
            avatarInitial,
            style: Theme.of(context).textTheme.titleMedium?.copyWith(
              color: scheme.onPrimaryContainer,
              fontWeight: FontWeight.w700,
            ),
          ),
        ),
      ],
    );
  }
}

class _HomeWeatherSection extends StatelessWidget {
  const _HomeWeatherSection({
    required this.weather,
    required this.isLoading,
    required this.onRefresh,
  });

  final WeatherSnapshot weather;
  final bool isLoading;
  final VoidCallback onRefresh;

  static ({IconData icon, Color color}) _resolveVisual(
    String iconKey,
    ColorScheme scheme,
    AegisSemanticColors semantic,
  ) {
    switch (iconKey) {
      case 'sunny':
        return (icon: Icons.wb_sunny_rounded, color: semantic.warning);
      case 'clear_night':
        return (icon: Icons.nights_stay_rounded, color: scheme.primary);
      case 'partly_cloudy':
        return (icon: Icons.wb_cloudy_rounded, color: semantic.warning);
      case 'partly_cloudy_night':
        return (icon: Icons.bedtime_rounded, color: scheme.primary);
      case 'cloudy':
        return (icon: Icons.cloud_rounded, color: scheme.secondary);
      case 'fog':
        return (icon: Icons.foggy, color: semantic.mutedText);
      case 'drizzle':
        return (icon: Icons.grain_rounded, color: scheme.secondary);
      case 'rain':
        return (icon: Icons.umbrella_rounded, color: scheme.secondary);
      case 'snow':
        return (icon: Icons.ac_unit_rounded, color: scheme.secondary);
      case 'thunderstorm':
        return (icon: Icons.thunderstorm_rounded, color: semantic.danger);
      default:
        return (icon: Icons.cloud_rounded, color: scheme.secondary);
    }
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final ({IconData icon, Color color}) visual = _resolveVisual(
      weather.iconKey,
      scheme,
      semantic,
    );
    final String resolvedLocation = weather.locationName.trim().isNotEmpty
        ? weather.locationName.trim()
        : 'Vị trí hiện tại';
    final String conditionLabel = weather.conditionLabel.trim().isNotEmpty
        ? weather.conditionLabel.trim()
        : 'Thời tiết hiện tại';

    final List<Widget> subMetrics = <Widget>[
      _WeatherSubMetricTile(
        icon: Icons.device_thermostat_rounded,
        label: 'Cảm nhận',
        value: '${weather.apparentTemperatureC.round()}°C',
        accentColor: semantic.warning,
      ),
      _WeatherSubMetricTile(
        icon: Icons.water_drop_outlined,
        label: 'Độ ẩm',
        value: '${weather.humidityPercent}%',
        accentColor: scheme.secondary,
      ),
      _WeatherSubMetricTile(
        icon: Icons.air_rounded,
        label: 'Gió',
        value: '${weather.windSpeedKmh.round()} km/h',
        accentColor: scheme.primary,
      ),
      _WeatherSubMetricTile(
        icon: Icons.speed_rounded,
        label: 'Áp suất',
        value: '${weather.pressureHpa.round()} hPa',
        accentColor: semantic.mutedText,
      ),
    ];

    return Column(
      key: const Key('home_weather_card'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: <Widget>[
            Container(
              width: 42,
              height: 42,
              decoration: BoxDecoration(
                color: visual.color.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(AegisRadius.md),
              ),
              alignment: Alignment.center,
              child: Icon(
                visual.icon,
                key: const Key('home_weather_condition_icon'),
                size: 22,
                color: visual.color,
              ),
            ),
            const SizedBox(width: AegisSpacing.sm + 2),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(
                    conditionLabel,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.titleMedium?.copyWith(
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Row(
                    children: <Widget>[
                      ExcludeSemantics(
                        child: Icon(
                          Icons.location_on_outlined,
                          size: 14,
                          color: semantic.mutedText,
                        ),
                      ),
                      const SizedBox(width: 3),
                      Expanded(
                        child: Text(
                          resolvedLocation,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
            const SizedBox(width: AegisSpacing.xs),
            ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 84),
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerRight,
                child: Text(
                  '${weather.temperatureC.round()}°C',
                  maxLines: 1,
                  style: Theme.of(context).textTheme.headlineMedium?.copyWith(
                    fontWeight: FontWeight.w700,
                    height: 1.0,
                    letterSpacing: -0.6,
                    color: scheme.onSurface,
                  ),
                ),
              ),
            ),
            IconButton(
              key: const Key('home_weather_refresh_button'),
              onPressed: isLoading ? null : onRefresh,
              tooltip: 'Làm mới thời tiết',
              iconSize: 20,
              constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
              padding: EdgeInsets.zero,
              icon: Icon(Icons.refresh_rounded, color: semantic.mutedText),
            ),
          ],
        ),
        const SizedBox(height: AegisSpacing.sm + 2),
        LayoutBuilder(
          builder: (BuildContext context, BoxConstraints constraints) {
            if (constraints.maxWidth >= 460) {
              return Row(
                children: <Widget>[
                  Expanded(child: subMetrics[0]),
                  const SizedBox(width: AegisSpacing.sm),
                  Expanded(child: subMetrics[1]),
                  const SizedBox(width: AegisSpacing.sm),
                  Expanded(child: subMetrics[2]),
                  const SizedBox(width: AegisSpacing.sm),
                  Expanded(child: subMetrics[3]),
                ],
              );
            }
            return Column(
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Expanded(child: subMetrics[0]),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(child: subMetrics[1]),
                  ],
                ),
                const SizedBox(height: AegisSpacing.sm),
                Row(
                  children: <Widget>[
                    Expanded(child: subMetrics[2]),
                    const SizedBox(width: AegisSpacing.sm),
                    Expanded(child: subMetrics[3]),
                  ],
                ),
              ],
            );
          },
        ),
      ],
    );
  }
}

class _WeatherSubMetricTile extends StatelessWidget {
  const _WeatherSubMetricTile({
    required this.icon,
    required this.label,
    required this.value,
    required this.accentColor,
  });

  final IconData icon;
  final String label;
  final String value;
  final Color accentColor;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AegisSpacing.sm + 2,
        vertical: AegisSpacing.xs + 2,
      ),
      decoration: BoxDecoration(
        color: scheme.surfaceContainerLow,
        borderRadius: BorderRadius.circular(AegisRadius.md),
        border: Border.all(color: semantic.cardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Row(
            children: <Widget>[
              ExcludeSemantics(child: Icon(icon, size: 14, color: accentColor)),
              const SizedBox(width: AegisSpacing.xs),
              Expanded(
                child: Text(
                  label,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(context).textTheme.labelSmall,
                ),
              ),
            ],
          ),
          const SizedBox(height: 2),
          Text(
            value,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.titleSmall?.copyWith(
              fontWeight: FontWeight.w700,
            ),
          ),
        ],
      ),
    );
  }
}

class _HomeWeatherPermissionStrip extends StatelessWidget {
  const _HomeWeatherPermissionStrip({
    required this.status,
    required this.isLoading,
    required this.onAction,
  });

  final DeviceLocationStatus status;
  final bool isLoading;
  final VoidCallback onAction;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isServiceDisabled =
        status == DeviceLocationStatus.serviceDisabled;

    final Widget iconBox = Container(
      width: 36,
      height: 36,
      decoration: BoxDecoration(
        color: isServiceDisabled
            ? semantic.warningContainer
            : scheme.primaryContainer,
        borderRadius: BorderRadius.circular(AegisRadius.md),
      ),
      alignment: Alignment.center,
      child: Icon(
        isServiceDisabled
            ? Icons.location_off_outlined
            : Icons.location_on_outlined,
        size: 18,
        color: isServiceDisabled
            ? semantic.onWarningContainer
            : scheme.onPrimaryContainer,
      ),
    );

    final Widget copyColumn = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Text(
          isServiceDisabled
              ? 'Dịch vụ vị trí đang tắt'
              : 'Thời tiết địa phương',
          style: Theme.of(context).textTheme.titleSmall?.copyWith(
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(height: 2),
        Text(
          isServiceDisabled
              ? 'Bật Định vị trên thiết bị rồi thử tải lại.'
              : 'Bật vị trí gần đúng để xem thời tiết hiện tại.',
          style: Theme.of(context).textTheme.bodySmall,
        ),
      ],
    );

    final Widget ctaButton = FilledButton.tonalIcon(
      key: const Key('home_weather_enable_location_button'),
      style: FilledButton.styleFrom(
        minimumSize: const Size(48, 48),
        padding: const EdgeInsets.symmetric(horizontal: AegisSpacing.md),
      ),
      onPressed: isLoading ? null : onAction,
      icon: Icon(
        isServiceDisabled
            ? Icons.refresh_rounded
            : Icons.my_location_rounded,
        size: 18,
      ),
      label: Text(isServiceDisabled ? 'Thử lại' : 'Bật vị trí'),
    );

    return LayoutBuilder(
      key: const Key('home_weather_permission_card'),
      builder: (BuildContext context, BoxConstraints constraints) {
        final bool inlineAction =
            constraints.maxWidth >= 320 &&
            MediaQuery.textScalerOf(context).scale(14) <= 16.5;
        if (inlineAction) {
          return Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: <Widget>[
              iconBox,
              const SizedBox(width: AegisSpacing.sm + 2),
              Expanded(child: copyColumn),
              const SizedBox(width: AegisSpacing.sm),
              ctaButton,
            ],
          );
        }
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                iconBox,
                const SizedBox(width: AegisSpacing.sm + 2),
                Expanded(child: copyColumn),
              ],
            ),
            const SizedBox(height: AegisSpacing.sm),
            Align(
              alignment: AlignmentDirectional.centerEnd,
              child: ctaButton,
            ),
          ],
        );
      },
    );
  }
}

class _HomeBriefingCard extends StatelessWidget {
  const _HomeBriefingCard({
    required this.controller,
    required this.todayOrOverdueTaskCount,
    required this.overdueTasks,
    required this.dueTodayTasks,
    required this.openTaskCount,
    required this.temperatureSensor,
  });

  final CompanionController controller;
  final int todayOrOverdueTaskCount;
  final List<TaskItem> overdueTasks;
  final List<TaskItem> dueTodayTasks;
  final int openTaskCount;
  final ConnectedDevice? temperatureSensor;

  static String _formatCalendarEventTime(Object? rawStart) {
    final String text = (rawStart is String ? rawStart : '${rawStart ?? ''}')
        .trim();
    if (text.isEmpty) {
      return '';
    }
    final DateTime? parsed = DateTime.tryParse(text);
    if (parsed == null) {
      return text;
    }
    final DateTime local = parsed.isUtc ? parsed.toLocal() : parsed;
    final String hh = local.hour.toString().padLeft(2, '0');
    final String mm = local.minute.toString().padLeft(2, '0');
    return '$hh:$mm';
  }

  ({
    IconData icon,
    String title,
    String subtitle,
    Color bg,
    Color fg,
    VoidCallback onTap,
  })
  _resolvePriorityReminder(
    BuildContext context,
    ColorScheme scheme,
    AegisSemanticColors semantic,
  ) {
    if (controller.pendingApprovals.isNotEmpty) {
      final ApprovalRequestInfo first = controller.pendingApprovals.first;
      final String target = controller.resolveApprovalTargetLabel(first);
      return (
        icon: Icons.verified_user_outlined,
        title:
            'Có ${controller.pendingApprovals.length} yêu cầu phê duyệt đang chờ xác thực',
        subtitle: target.isNotEmpty
            ? '${first.toolName} • $target'
            : first.toolName,
        bg: semantic.dangerContainer,
        fg: semantic.onDangerContainer,
        onTap: () => controller.selectTab(CompanionController.tabAlerts),
      );
    }
    if (overdueTasks.isNotEmpty) {
      final TaskItem first = overdueTasks.first;
      return (
        icon: Icons.schedule_rounded,
        title: 'Có ${overdueTasks.length} công việc quá hạn: ${first.title}',
        subtitle: 'Hạn: ${first.dueDate} • Chạm để xử lý',
        bg: semantic.warningContainer,
        fg: semantic.onWarningContainer,
        onTap: () => controller.selectTab(CompanionController.tabWorkspace),
      );
    }
    if (dueTodayTasks.isNotEmpty) {
      final TaskItem first = dueTodayTasks.first;
      return (
        icon: Icons.event_available_rounded,
        title: 'Hôm nay cần làm: ${first.title}',
        subtitle: dueTodayTasks.length > 1
            ? 'Và ${dueTodayTasks.length - 1} công việc khác đến hạn hôm nay'
            : 'Chạm để mở Công việc & Phiên',
        bg: semantic.warningContainer,
        fg: semantic.onWarningContainer,
        onTap: () => controller.selectTab(CompanionController.tabWorkspace),
      );
    }
    if (controller.bridgeAlerts.isNotEmpty) {
      final BridgeAlertEvent alert = controller.bridgeAlerts.first;
      final bool isCritical = alert.severity.toLowerCase() == 'critical';
      return (
        icon: Icons.notifications_active_outlined,
        title: 'Cảnh báo mới: ${alert.title}',
        subtitle: alert.message.isNotEmpty
            ? alert.message
            : 'Chạm để xem chi tiết cảnh báo',
        bg: isCritical ? semantic.dangerContainer : semantic.warningContainer,
        fg: isCritical
            ? semantic.onDangerContainer
            : semantic.onWarningContainer,
        onTap: () => controller.selectTab(CompanionController.tabAlerts),
      );
    }
    if (controller.upcomingCalendarEvents.isNotEmpty) {
      final Map<String, Object?> nextEvent =
          controller.upcomingCalendarEvents.first;
      final String rawTitle = ((nextEvent['title'] as String?) ?? '').trim();
      final String title = rawTitle.isNotEmpty ? rawTitle : 'Sự kiện sắp tới';
      final String timeLabel = _formatCalendarEventTime(
        nextEvent['start_time'],
      );
      final String location = ((nextEvent['location'] as String?) ?? '').trim();
      final List<String> details = <String>[
        if (timeLabel.isNotEmpty) timeLabel,
        if (location.isNotEmpty) location,
      ];
      return (
        icon: Icons.calendar_today_rounded,
        title: 'Lịch sắp tới: $title',
        subtitle: details.isNotEmpty
            ? details.join(' • ')
            : 'Chạm để trao đổi cùng Trợ lý Aegis',
        bg: scheme.secondaryContainer,
        fg: scheme.onSecondaryContainer,
        onTap: controller.openAssistant,
      );
    }
    if (!controller.isCoreOnline) {
      return (
        icon: Icons.cloud_off_rounded,
        title: 'Assistant Core tạm thời ngoại tuyến',
        subtitle: 'Chạm để kiểm tra kết nối và thử đồng bộ lại',
        bg: semantic.warningContainer,
        fg: semantic.onWarningContainer,
        onTap: () => controller.selectTab(CompanionController.tabProfile),
      );
    }
    if (openTaskCount > 0) {
      return (
        icon: Icons.task_alt_rounded,
        title: 'Bạn còn $openTaskCount công việc đang mở',
        subtitle: 'Chạm để quản lý danh sách công việc và phiên',
        bg: scheme.primaryContainer,
        fg: scheme.onPrimaryContainer,
        onTap: () => controller.selectTab(CompanionController.tabWorkspace),
      );
    }
    return (
      icon: Icons.auto_awesome_rounded,
      title: 'Mọi hệ thống đang ổn định',
      subtitle: 'Chạm để bắt đầu trao đổi cùng Trợ lý Aegis',
      bg: scheme.primaryContainer,
      fg: scheme.onPrimaryContainer,
      onTap: controller.openAssistant,
    );
  }

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final reminder = _resolvePriorityReminder(context, scheme, semantic);

    final Widget metricTasks = _BriefingMetricTile(
      tileKey: const Key('briefing_metric_tasks'),
      icon: Icons.checklist_rounded,
      label: 'Task hôm nay',
      value: '$todayOrOverdueTaskCount',
      accentColor: scheme.primary,
      onTap: () => controller.selectTab(CompanionController.tabWorkspace),
    );
    final Widget? metricEnvironment = temperatureSensor != null
        ? _BriefingMetricTile(
            tileKey: const Key('briefing_metric_environment'),
            icon: Icons.thermostat_rounded,
            label: 'Nhiệt độ phòng',
            value: temperatureSensor!.displayValue,
            accentColor: scheme.secondary,
          )
        : (controller.bridgeAlerts.isNotEmpty
              ? _BriefingMetricTile(
                  tileKey: const Key('briefing_metric_environment'),
                  icon: Icons.notifications_active_outlined,
                  label: 'Cảnh báo',
                  value: '${controller.bridgeAlerts.length}',
                  accentColor: semantic.warning,
                  onTap: () =>
                      controller.selectTab(CompanionController.tabAlerts),
                )
              : null);

    final WeatherSnapshot? weather = controller.weather;
    final DeviceLocationStatus? locationStatus =
        controller.weatherLocationStatus;
    Widget? weatherSection;
    if (weather != null) {
      weatherSection = _HomeWeatherSection(
        weather: weather,
        isLoading: controller.isLoadingWeather,
        onRefresh: () =>
            unawaited(controller.refreshWeather(requestPermission: false)),
      );
    } else if (controller.location != null &&
        (locationStatus == DeviceLocationStatus.permissionDenied ||
            locationStatus == DeviceLocationStatus.serviceDisabled)) {
      final bool shouldRequestPermission =
          locationStatus == DeviceLocationStatus.permissionDenied;
      weatherSection = _HomeWeatherPermissionStrip(
        status: locationStatus!,
        isLoading: controller.isLoadingWeather,
        onAction: () => unawaited(
          controller.refreshWeather(
            requestPermission: shouldRequestPermission,
          ),
        ),
      );
    }

    return Container(
      key: const Key('home_briefing_card'),
      decoration: BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: <Color>[
            scheme.surfaceContainer,
            scheme.surfaceContainerHigh.withValues(alpha: 0.72),
          ],
        ),
        borderRadius: BorderRadius.circular(AegisRadius.lg),
        border: Border.all(
          color: scheme.primary.withValues(alpha: 0.35),
          width: 1.2,
        ),
      ),
      padding: const EdgeInsets.all(AegisSpacing.lg),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          if (weatherSection != null) ...<Widget>[
            weatherSection,
            Divider(
              key: const Key('home_weather_briefing_divider'),
              height: AegisSpacing.lg * 1.25,
              color: semantic.cardBorder,
            ),
          ],
          Row(
            children: <Widget>[
              ExcludeSemantics(
                child: Icon(
                  Icons.auto_awesome_rounded,
                  size: weatherSection != null ? 14 : 18,
                  color: scheme.secondary,
                ),
              ),
              SizedBox(
                width: weatherSection != null
                    ? AegisSpacing.xs
                    : AegisSpacing.sm,
              ),
              Expanded(
                child: Text(
                  'Home Briefing',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style:
                      (weatherSection != null
                              ? Theme.of(context).textTheme.labelMedium
                                    ?.copyWith(color: semantic.mutedText)
                              : Theme.of(context).textTheme.titleMedium)
                          ?.copyWith(fontWeight: FontWeight.w700),
                ),
              ),
            ],
          ),
          SizedBox(
            height: weatherSection != null ? AegisSpacing.sm : AegisSpacing.md,
          ),
          Material(
            color: reminder.bg,
            borderRadius: BorderRadius.circular(AegisRadius.md),
            child: InkWell(
              key: const Key('home_briefing_action_tile'),
              onTap: reminder.onTap,
              borderRadius: BorderRadius.circular(AegisRadius.md),
              child: ConstrainedBox(
                constraints: const BoxConstraints(minHeight: 52),
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AegisSpacing.md,
                    vertical: AegisSpacing.md,
                  ),
                  child: Row(
                    children: <Widget>[
                      Icon(reminder.icon, size: 22, color: reminder.fg),
                      const SizedBox(width: AegisSpacing.md),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: <Widget>[
                            Text(
                              reminder.title,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.titleSmall
                                  ?.copyWith(
                                    color: reminder.fg,
                                    fontWeight: FontWeight.w700,
                                  ),
                            ),
                            if (reminder.subtitle.isNotEmpty) ...<Widget>[
                              const SizedBox(height: 2),
                              Text(
                                reminder.subtitle,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: Theme.of(context).textTheme.bodySmall
                                    ?.copyWith(
                                      color: reminder.fg.withValues(
                                        alpha: 0.9,
                                      ),
                                    ),
                              ),
                            ],
                          ],
                        ),
                      ),
                      const SizedBox(width: AegisSpacing.xs),
                      Icon(
                        Icons.chevron_right_rounded,
                        size: 20,
                        color: reminder.fg,
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
          const SizedBox(height: AegisSpacing.md),
          if (metricEnvironment != null)
            Row(
              children: <Widget>[
                Expanded(child: metricTasks),
                const SizedBox(width: AegisSpacing.sm),
                Expanded(child: metricEnvironment),
              ],
            )
          else
            metricTasks,
        ],
      ),
    );
  }
}

class _BriefingMetricTile extends StatelessWidget {
  const _BriefingMetricTile({
    required this.tileKey,
    required this.icon,
    required this.label,
    required this.value,
    required this.accentColor,
    this.onTap,
  });

  final Key tileKey;
  final IconData icon;
  final String label;
  final String value;
  final Color accentColor;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Material(
      key: tileKey,
      color: scheme.surfaceContainerLow,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.md),
        side: BorderSide(color: semantic.cardBorder),
      ),
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(AegisRadius.md),
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 56),
          child: Padding(
            padding: const EdgeInsets.symmetric(
              horizontal: AegisSpacing.md,
              vertical: AegisSpacing.sm + 2,
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Icon(icon, size: 15, color: accentColor),
                    const SizedBox(width: AegisSpacing.xs),
                    Expanded(
                      child: Text(
                        label,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: Theme.of(context).textTheme.labelSmall,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: AegisSpacing.xs),
                Text(
                  value,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: Theme.of(context).textTheme.titleMedium?.copyWith(
                    fontWeight: FontWeight.w700,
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

class _EmptyDevicesQuickActionsCard extends StatelessWidget {
  const _EmptyDevicesQuickActionsCard({
    required this.controller,
    required this.onOpenAddDevice,
  });

  final CompanionController controller;
  final VoidCallback onOpenAddDevice;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Card(
      child: Padding(
        padding: const EdgeInsets.all(AegisSpacing.lg),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              'Lối tắt nhanh',
              style: Theme.of(context).textTheme.titleSmall,
            ),
            const SizedBox(height: AegisSpacing.md),
            Wrap(
              spacing: AegisSpacing.sm,
              runSpacing: AegisSpacing.sm,
              children: <Widget>[
                ActionChip(
                  avatar: Icon(
                    Icons.chat_bubble_outline_rounded,
                    size: 16,
                    color: scheme.primary,
                  ),
                  label: const Text('Hỏi Trợ lý'),
                  onPressed: controller.openAssistant,
                ),
                ActionChip(
                  avatar: Icon(
                    Icons.task_alt_rounded,
                    size: 16,
                    color: scheme.primary,
                  ),
                  label: const Text('Công việc & Phiên'),
                  onPressed: () =>
                      controller.selectTab(CompanionController.tabWorkspace),
                ),
                ActionChip(
                  avatar: Icon(
                    Icons.notifications_none_rounded,
                    size: 16,
                    color: scheme.primary,
                  ),
                  label: const Text('Thông báo & Phê duyệt'),
                  onPressed: () =>
                      controller.selectTab(CompanionController.tabAlerts),
                ),
              ],
            ),
            if (controller.canOnboardDevices) ...<Widget>[
              const SizedBox(height: AegisSpacing.md),
              FilledButton.icon(
                key: const Key('home_add_device_button'),
                onPressed: onOpenAddDevice,
                icon: const Icon(Icons.radar_rounded, size: 18),
                label: const Text('+ Thêm thiết bị'),
              ),
            ],
            const SizedBox(height: AegisSpacing.md),
            Text(
              'Các Connected Device được cấp quyền qua Device Bridge sẽ tự động xuất hiện tại đây.',
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                color: semantic.mutedText,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _FilterTabButton extends StatelessWidget {
  const _FilterTabButton({
    required this.tab,
    required this.selected,
    required this.onTap,
  });

  final _HomeFilterTab tab;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    return Semantics(
      button: true,
      selected: selected,
      label: tab.label,
      child: InkWell(
        key: tab.widgetKey,
        onTap: onTap,
        borderRadius: BorderRadius.circular(AegisRadius.md),
        child: ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 48, minWidth: 48),
          child: Padding(
            padding: const EdgeInsets.symmetric(
              horizontal: AegisSpacing.md,
              vertical: AegisSpacing.sm,
            ),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Text(
                  tab.label,
                  style: Theme.of(context).textTheme.labelLarge?.copyWith(
                    color: selected ? scheme.onSurface : semantic.mutedText,
                    fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
                  ),
                ),
                const SizedBox(height: 5),
                if (selected)
                  Transform.rotate(
                    angle: math.pi / 4,
                    child: Container(
                      key: const Key('home_filter_active_diamond'),
                      width: 6,
                      height: 6,
                      decoration: BoxDecoration(
                        color: scheme.primary,
                        borderRadius: BorderRadius.circular(1.5),
                      ),
                    ),
                  )
                else
                  const SizedBox(height: 6, width: 6),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _BentoDeviceCard extends StatelessWidget {
  const _BentoDeviceCard({
    required this.device,
    required this.subtitle,
    required this.isFavorite,
    required this.onToggleFavorite,
    required this.onExecuteAction,
    this.onTapBody,
  });

  final ConnectedDevice device;
  final String subtitle;
  final bool isFavorite;
  final VoidCallback onToggleFavorite;
  final void Function(String action, Object? value) onExecuteAction;
  final VoidCallback? onTapBody;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final bool isHighRisk = device.riskTier == 'high';
    final bool isActive =
        device.controlType == 'toggle' && device.isToggleOn;

    final Color borderColor = isHighRisk
        ? semantic.danger.withValues(alpha: 0.55)
        : (isActive
              ? scheme.primary.withValues(alpha: 0.5)
              : semantic.cardBorder);
    final Color cardSurface = isActive
        ? scheme.surfaceContainerHigh
        : scheme.surfaceContainer;

    final Widget favoriteButton = IconButton(
      key: Key('connected_device_favorite_${device.deviceId}'),
      onPressed: onToggleFavorite,
      tooltip: isFavorite ? 'Bỏ yêu thích' : 'Ghim yêu thích',
      iconSize: 20,
      constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
      padding: EdgeInsets.zero,
      icon: Icon(
        isFavorite ? Icons.star_rounded : Icons.star_outline_rounded,
        color: isFavorite ? semantic.warning : semantic.mutedText,
      ),
    );

    return Material(
      key: Key('connected_device_card_${device.deviceId}'),
      color: cardSurface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AegisRadius.lg),
        side: BorderSide(color: borderColor, width: isActive || isHighRisk ? 1.3 : 1),
      ),
      child: InkWell(
        onTap: onTapBody,
        onLongPress: onToggleFavorite,
        borderRadius: BorderRadius.circular(AegisRadius.lg),
        child: Padding(
          padding: const EdgeInsets.all(AegisSpacing.md),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Row(
                children: <Widget>[
                  Container(
                    width: 40,
                    height: 40,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: isHighRisk
                          ? semantic.dangerContainer
                          : (isActive
                                ? scheme.primaryContainer
                                : scheme.surfaceContainerLow),
                    ),
                    child: Icon(
                      deviceVisualIcon(device),
                      size: 20,
                      color: isHighRisk
                          ? semantic.onDangerContainer
                          : (isActive
                                ? scheme.onPrimaryContainer
                                : semantic.mutedText),
                    ),
                  ),
                  const Spacer(),
                  if (device.controlType == 'toggle')
                    Switch(
                      key: Key('connected_device_toggle_${device.deviceId}'),
                      value: device.isToggleOn,
                      onChanged: (bool next) => onExecuteAction(
                        next ? 'turn_on' : 'turn_off',
                        null,
                      ),
                    )
                  else
                    favoriteButton,
                ],
              ),
              const SizedBox(height: AegisSpacing.xs),
              Text(
                device.name,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.titleSmall?.copyWith(
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 2),
              Text(
                isHighRisk ? '$subtitle • HIGH' : subtitle,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.labelSmall?.copyWith(
                  color: isHighRisk ? semantic.danger : semantic.mutedText,
                  fontWeight: isHighRisk ? FontWeight.w700 : null,
                ),
              ),
              const Spacer(),
              _buildBottomControl(context, favoriteButton),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildBottomControl(BuildContext context, Widget favoriteButton) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    switch (device.controlType) {
      case 'toggle':
        return Row(
          children: <Widget>[
            Expanded(
              child: Text(
                deviceFriendlyStateLabel(device),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: Theme.of(context).textTheme.labelLarge?.copyWith(
                  color: device.isToggleOn
                      ? scheme.primary
                      : semantic.mutedText,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ),
            favoriteButton,
          ],
        );
      case 'slider':
        return _BentoSliderControl(
          device: device,
          onCommit: (Object value) => onExecuteAction('set_value', value),
        );
      case 'button':
        final String rawLabel =
            ((device.attributes['action_label'] as String?) ?? '').trim();
        final String label = rawLabel.isNotEmpty ? rawLabel : 'Kích hoạt';
        return SizedBox(
          width: double.infinity,
          child: FilledButton.tonal(
            key: Key('connected_device_button_${device.deviceId}'),
            style: FilledButton.styleFrom(
              minimumSize: const Size(48, 48),
              padding: const EdgeInsets.symmetric(horizontal: AegisSpacing.sm),
            ),
            onPressed: () => onExecuteAction('trigger', null),
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ),
        );
      case 'sensor':
      default:
        return Container(
          key: Key('connected_device_sensor_${device.deviceId}'),
          padding: const EdgeInsets.symmetric(
            horizontal: AegisSpacing.sm + 2,
            vertical: AegisSpacing.xs,
          ),
          decoration: BoxDecoration(
            color: scheme.surfaceContainerLow,
            borderRadius: BorderRadius.circular(AegisRadius.pill),
            border: Border.all(color: semantic.cardBorder),
          ),
          child: Text(
            device.displayValue,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.titleSmall?.copyWith(
              fontWeight: FontWeight.w700,
            ),
          ),
        );
    }
  }
}

class _BentoSliderControl extends StatefulWidget {
  const _BentoSliderControl({
    required this.device,
    required this.onCommit,
  });

  final ConnectedDevice device;
  final void Function(Object value) onCommit;

  @override
  State<_BentoSliderControl> createState() => _BentoSliderControlState();
}

class _BentoSliderControlState extends State<_BentoSliderControl> {
  double? _draftValue;

  @override
  void didUpdateWidget(covariant _BentoSliderControl oldWidget) {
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
    final String valueLabel = device.unit.isNotEmpty
        ? '${device.sliderUsesIntegerSteps ? current.round() : current.toStringAsFixed(1)} ${device.unit}'
        : (device.sliderUsesIntegerSteps
              ? '${current.round()}'
              : current.toStringAsFixed(1));

    return Row(
      children: <Widget>[
        Text(
          valueLabel,
          style: Theme.of(context).textTheme.labelMedium?.copyWith(
            color: Theme.of(context).colorScheme.primary,
            fontWeight: FontWeight.w700,
          ),
        ),
        const SizedBox(width: 4),
        Expanded(
          child: SliderTheme(
            data: SliderTheme.of(context).copyWith(
              trackHeight: 4,
              thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 7),
              overlayShape: const RoundSliderOverlayShape(overlayRadius: 14),
            ),
            child: Slider(
              key: Key('connected_device_slider_${device.deviceId}'),
              min: min,
              max: max,
              divisions: divisions,
              value: current,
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
                widget.onCommit(formatted);
              },
            ),
          ),
        ),
      ],
    );
  }
}
