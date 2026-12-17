import 'dart:async';
import 'dart:math' as math;

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/assistant_chat_view.dart';
import 'package:aegis_companion/companion_ui/connected_device_detail_sheet.dart';
import 'package:aegis_companion/companion_ui/connections_extensions_view.dart';
import 'package:aegis_companion/companion_ui/device_onboarding_sheet.dart';
import 'package:aegis_companion/companion_ui/home_bento_view.dart';
import 'package:aegis_companion/companion_ui/notifications_approvals_view.dart';
import 'package:aegis_companion/companion_ui/pairing_screen.dart';
import 'package:aegis_companion/companion_ui/personal_workspace_view.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

class AegisCompanionApp extends StatefulWidget {
  const AegisCompanionApp({
    super.key,
    required this.controller,
    this.initialLink,
    this.clock,
    this.onOpenDeviceDetail,
  });

  final CompanionController controller;
  final String? initialLink;
  final DateTime Function()? clock;
  final void Function(ConnectedDevice device)? onOpenDeviceDetail;

  @override
  State<AegisCompanionApp> createState() => _AegisCompanionAppState();
}

class _AegisCompanionAppState extends State<AegisCompanionApp>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(widget.controller.setAppForegroundState(true));
    unawaited(widget.controller.initialize(initialLink: widget.initialLink));
  }

  @override
  void didUpdateWidget(covariant AegisCompanionApp oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      unawaited(oldWidget.controller.setAppForegroundState(false));
      unawaited(widget.controller.setAppForegroundState(true));
      unawaited(widget.controller.initialize(initialLink: widget.initialLink));
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    switch (state) {
      case AppLifecycleState.resumed:
      case AppLifecycleState.inactive:
        unawaited(widget.controller.setAppForegroundState(true));
      case AppLifecycleState.hidden:
      case AppLifecycleState.paused:
      case AppLifecycleState.detached:
        unawaited(widget.controller.setAppForegroundState(false));
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    unawaited(widget.controller.setAppForegroundState(false));
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Aegis',
      debugShowCheckedModeBanner: false,
      theme: AegisTheme.light(),
      darkTheme: AegisTheme.dark(),
      themeMode: ThemeMode.system,
      home: _AegisHomeShell(
        controller: widget.controller,
        clock: widget.clock,
        onOpenDeviceDetail: widget.onOpenDeviceDetail,
      ),
    );
  }
}

class _AegisHomeShell extends StatefulWidget {
  const _AegisHomeShell({
    required this.controller,
    this.clock,
    this.onOpenDeviceDetail,
  });

  final CompanionController controller;
  final DateTime Function()? clock;
  final void Function(ConnectedDevice device)? onOpenDeviceDetail;

  @override
  State<_AegisHomeShell> createState() => _AegisHomeShellState();
}

class _AegisHomeShellState extends State<_AegisHomeShell> {
  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_onChanged);
  }

  @override
  void didUpdateWidget(covariant _AegisHomeShell oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onChanged);
      widget.controller.addListener(_onChanged);
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onChanged);
    super.dispose();
  }

  void _onChanged() {
    if (mounted) {
      setState(() {});
    }
  }

  String _subtitleForTab(int tab) {
    switch (tab) {
      case CompanionController.tabWorkspace:
        return 'Công việc & Phiên';
      case CompanionController.tabAlerts:
        return 'Thông báo & Phê duyệt';
      case CompanionController.tabProfile:
        return 'Cá nhân & Thiết bị';
      case CompanionController.tabAssistant:
        return 'Trợ lý Aegis';
      case CompanionController.tabHome:
      default:
        final String userId = widget.controller.credentials?.userId ?? '';
        return userId.isNotEmpty
            ? 'Trợ lý Cá nhân • $userId'
            : 'Trợ lý Cá nhân';
    }
  }

  @override
  Widget build(BuildContext context) {
    final CompanionController controller = widget.controller;
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);

    if (!controller.initialized) {
      return Scaffold(
        body: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Container(
                width: 56,
                height: 56,
                decoration: BoxDecoration(
                  color: scheme.primaryContainer,
                  borderRadius: BorderRadius.circular(AegisRadius.lg),
                ),
                child: Icon(
                  Icons.shield_outlined,
                  size: 30,
                  color: scheme.onPrimaryContainer,
                ),
              ),
              const SizedBox(height: AegisSpacing.lg),
              const SizedBox(
                width: 24,
                height: 24,
                child: CircularProgressIndicator(strokeWidth: 2.5),
              ),
            ],
          ),
        ),
      );
    }

    if (!controller.isPaired) {
      return PairingScreen(controller: controller);
    }

    final int tab = controller.selectedTabIndex;
    final bool isAssistantOpen = controller.isAssistantOpen;
    final bool online = controller.isCoreOnline;
    final bool liveWs = controller.isRealtimeConnected;
    final int alertsBadgeCount =
        controller.pendingApprovals.length + controller.bridgeAlerts.length;

    return Scaffold(
      // Keep extendBody constant so Scaffold never reparents the IndexedStack body when toggling Assistant.
      extendBody: true,
      appBar: AppBar(
        leading: isAssistantOpen
            ? IconButton(
                key: const Key('assistant_back_button'),
                tooltip: 'Quay lại',
                onPressed: controller.closeAssistant,
                icon: const Icon(Icons.arrow_back_rounded),
              )
            : null,
        title: Row(
          children: <Widget>[
            if (!isAssistantOpen) ...<Widget>[
              Semantics(
                key: const Key('core_connection_indicator'),
                label: online
                    ? (liveWs
                          ? 'Assistant Core trực tuyến (kết nối thời gian thực)'
                          : 'Assistant Core trực tuyến (đang chờ)')
                    : 'Assistant Core ngoại tuyến',
                child: Tooltip(
                  message: online
                      ? (liveWs ? 'Trực tuyến (thời gian thực)' : 'Trực tuyến (chờ)')
                      : 'Ngoại tuyến',
                  child: Stack(
                    clipBehavior: Clip.none,
                    children: <Widget>[
                      Container(
                        width: 34,
                        height: 34,
                        decoration: BoxDecoration(
                          color: scheme.primaryContainer,
                          borderRadius: BorderRadius.circular(AegisRadius.sm),
                        ),
                        child: Icon(
                          Icons.shield_outlined,
                          size: 20,
                          color: scheme.onPrimaryContainer,
                        ),
                      ),
                      Positioned(
                        right: -2,
                        bottom: -2,
                        child: Container(
                          width: 11,
                          height: 11,
                          decoration: BoxDecoration(
                            color: online
                                ? (liveWs ? semantic.success : scheme.outline)
                                : semantic.warning,
                            shape: BoxShape.circle,
                            border: Border.all(
                              color: scheme.surface,
                              width: 2,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              const SizedBox(width: AegisSpacing.md),
            ],
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  Text(
                    'Aegis',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.titleMedium?.copyWith(
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  Text(
                    _subtitleForTab(tab),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.labelSmall,
                  ),
                ],
              ),
            ),
          ],
        ),
        actions: <Widget>[
          if (!online)
            Padding(
              padding: const EdgeInsets.only(right: AegisSpacing.xs),
              child: AegisStatusPill(
                label: 'Ngoại tuyến',
                icon: Icons.cloud_off_rounded,
                backgroundColor: semantic.warningContainer,
                foregroundColor: semantic.onWarningContainer,
              ),
            ),
          IconButton(
            onPressed: controller.isBusy
                ? null
                : () => unawaited(controller.refreshWorkspace()),
            icon: const Icon(Icons.refresh_rounded),
            tooltip: 'Làm mới dữ liệu',
          ),
          const SizedBox(width: AegisSpacing.xs),
        ],
      ),
      body: Column(
        children: <Widget>[
          if (!online)
            Container(
              key: const Key('offline_status_banner'),
              width: double.infinity,
              decoration: BoxDecoration(
                color: semantic.warningContainer,
                border: Border(
                  bottom: BorderSide(
                    color: semantic.warning.withValues(alpha: 0.35),
                  ),
                ),
              ),
              padding: const EdgeInsets.symmetric(
                horizontal: AegisSpacing.lg,
                vertical: AegisSpacing.sm,
              ),
              child: Row(
                children: <Widget>[
                  Icon(
                    Icons.cloud_off_rounded,
                    size: 18,
                    color: semantic.onWarningContainer,
                  ),
                  const SizedBox(width: AegisSpacing.sm),
                  Expanded(
                    child: Text(
                      'Assistant Core tạm thời ngoại tuyến — vui lòng kiểm tra Wi-Fi LAN / VPN.',
                      style: Theme.of(context).textTheme.bodySmall?.copyWith(
                        color: semantic.onWarningContainer,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                  TextButton(
                    key: const Key('offline_retry_button'),
                    onPressed: () => controller.refreshWorkspace(),
                    style: TextButton.styleFrom(
                      foregroundColor: semantic.onWarningContainer,
                    ),
                    child: const Text('Thử lại'),
                  ),
                ],
              ),
            ),
          Expanded(
            child: Stack(
              children: <Widget>[
                IndexedStack(
                  key: ValueKey<CompanionController>(controller),
                  index: tab,
                  children: <Widget>[
                    _ActiveTabGate(
                      active: tab == CompanionController.tabHome,
                      builder: (BuildContext context) => HomeBentoView(
                        controller: controller,
                        clock: widget.clock,
                        onOpenDeviceDetail:
                            widget.onOpenDeviceDetail ??
                            (ConnectedDevice device) {
                              unawaited(
                                showConnectedDeviceDetailSheet(
                                  context: context,
                                  controller: controller,
                                  initialDevice: device,
                                ),
                              );
                            },
                        onOpenAddDevice: () {
                          unawaited(
                            showDeviceOnboardingSheet(
                              context: context,
                              controller: controller,
                            ),
                          );
                        },
                      ),
                    ),
                    _ActiveTabGate(
                      active: tab == CompanionController.tabWorkspace,
                      builder: (BuildContext context) =>
                          PersonalWorkspaceView(controller: controller),
                    ),
                    _ActiveTabGate(
                      active: tab == CompanionController.tabAlerts,
                      builder: (BuildContext context) =>
                          NotificationsApprovalsView(controller: controller),
                    ),
                    _ActiveTabGate(
                      active: tab == CompanionController.tabProfile,
                      builder: (BuildContext context) =>
                          ConnectionsExtensionsView(
                            controller: controller,
                            onOpenAddDevice: () {
                              unawaited(
                                showDeviceOnboardingSheet(
                                  context: context,
                                  controller: controller,
                                ),
                              );
                            },
                          ),
                    ),
                    _ActiveTabGate(
                      active: tab == CompanionController.tabAssistant,
                      builder: (BuildContext context) =>
                          AssistantChatView(controller: controller),
                    ),
                  ],
                ),
                Positioned.fill(
                  child: _DraggableAssistantBubbleOverlay(
                    visible: !isAssistantOpen,
                    onTap: controller.openAssistant,
                    onLongPress: () =>
                        unawaited(controller.triggerQuickAssistVoice()),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
      bottomNavigationBar: isAssistantOpen
          ? null
          : BottomAppBar(
              color: scheme.surfaceContainer,
              surfaceTintColor: Colors.transparent,
              elevation: 0,
              height: 52,
              padding: const EdgeInsets.symmetric(
                horizontal: AegisSpacing.xs,
              ),
              child: Row(
                children: <Widget>[
                  Expanded(
                    child: _FlatNavItem(
                      itemKey: const Key('nav_tab_home'),
                      icon: Icons.home_outlined,
                      selectedIcon: Icons.home_rounded,
                      label: 'Trang chủ',
                      selected: tab == CompanionController.tabHome,
                      onTap: () => controller.selectTab(
                        CompanionController.tabHome,
                      ),
                    ),
                  ),
                  Expanded(
                    child: _FlatNavItem(
                      itemKey: const Key('nav_tab_workspace'),
                      icon: Icons.checklist_outlined,
                      selectedIcon: Icons.checklist_rounded,
                      label: 'Công việc & Phiên',
                      selected: tab == CompanionController.tabWorkspace,
                      onTap: () => controller.selectTab(
                        CompanionController.tabWorkspace,
                      ),
                    ),
                  ),
                  Expanded(
                    child: _FlatNavItem(
                      itemKey: const Key('nav_tab_alerts'),
                      icon: Icons.notifications_outlined,
                      selectedIcon: Icons.notifications_rounded,
                      label: 'Thông báo & Phê duyệt',
                      selected: tab == CompanionController.tabAlerts,
                      badgeCount: alertsBadgeCount,
                      onTap: () => controller.selectTab(
                        CompanionController.tabAlerts,
                      ),
                    ),
                  ),
                  Expanded(
                    child: _FlatNavItem(
                      itemKey: const Key('nav_tab_profile'),
                      icon: Icons.person_outline_rounded,
                      selectedIcon: Icons.person_rounded,
                      label: 'Cá nhân & Thiết bị',
                      selected: tab == CompanionController.tabProfile,
                      onTap: () => controller.selectTab(
                        CompanionController.tabProfile,
                      ),
                    ),
                  ),
                ],
              ),
            ),
    );
  }
}

class _DraggableAssistantBubbleOverlay extends StatefulWidget {
  const _DraggableAssistantBubbleOverlay({
    required this.visible,
    required this.onTap,
    required this.onLongPress,
  });

  final bool visible;
  final VoidCallback onTap;
  final VoidCallback onLongPress;

  @override
  State<_DraggableAssistantBubbleOverlay> createState() =>
      _DraggableAssistantBubbleOverlayState();
}

class _DraggableAssistantBubbleOverlayState
    extends State<_DraggableAssistantBubbleOverlay> {
  static const double _bubbleSize = 52;
  static const double _edgeMargin = AegisSpacing.lg;

  Offset? _position;
  bool _isDragging = false;

  @override
  void didUpdateWidget(covariant _DraggableAssistantBubbleOverlay oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!widget.visible && _isDragging) {
      _isDragging = false;
    }
  }

  Rect _safeBounds(BoxConstraints constraints, EdgeInsets padding) {
    final double minX = padding.left + _edgeMargin;
    final double maxX = math.max(
      minX,
      constraints.maxWidth - padding.right - _edgeMargin - _bubbleSize,
    );
    final double minY = padding.top + _edgeMargin;
    final double maxY = math.max(
      minY,
      constraints.maxHeight - padding.bottom - _edgeMargin - _bubbleSize,
    );
    return Rect.fromLTRB(minX, minY, maxX, maxY);
  }

  Offset _clampPosition(Offset candidate, Rect bounds) {
    return Offset(
      candidate.dx.clamp(bounds.left, bounds.right).toDouble(),
      candidate.dy.clamp(bounds.top, bounds.bottom).toDouble(),
    );
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.visible) {
      return const SizedBox.shrink();
    }

    final ColorScheme scheme = Theme.of(context).colorScheme;
    final EdgeInsets padding = MediaQuery.paddingOf(context);

    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        final Rect bounds = _safeBounds(constraints, padding);
        final Offset position = _position == null
            ? Offset(bounds.right, bounds.bottom)
            : _clampPosition(_position!, bounds);

        return Stack(
          children: <Widget>[
            Positioned(
              left: position.dx,
              top: position.dy,
              child: Semantics(
                button: true,
                selected: false,
                label: 'Trợ lý Aegis. Nhấn giữ để nói nhanh.',
                child: GestureDetector(
                  key: const Key('nav_assistant_fab'),
                  behavior: HitTestBehavior.opaque,
                  dragStartBehavior: DragStartBehavior.down,
                  onTap: widget.onTap,
                  onLongPress: widget.onLongPress,
                  onPanStart: (_) {
                    setState(() {
                      _isDragging = true;
                      _position = position;
                    });
                  },
                  onPanUpdate: (DragUpdateDetails details) {
                    setState(() {
                      _position = _clampPosition(
                        (_position ?? position) + details.delta,
                        bounds,
                      );
                    });
                  },
                  onPanEnd: (_) {
                    if (_isDragging) {
                      setState(() {
                        _isDragging = false;
                      });
                    }
                  },
                  onPanCancel: () {
                    if (_isDragging) {
                      setState(() {
                        _isDragging = false;
                      });
                    }
                  },
                  child: SizedBox(
                    width: _bubbleSize,
                    height: _bubbleSize,
                    child: Material(
                      color: scheme.primary,
                      shape: const CircleBorder(),
                      elevation: _isDragging ? 8 : 4,
                      shadowColor: scheme.shadow.withValues(alpha: 0.3),
                      child: Center(
                        child: Icon(
                          Icons.auto_awesome_rounded,
                          size: 24,
                          color: scheme.onPrimary,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );
  }
}

class _ActiveTabGate extends StatefulWidget {
  const _ActiveTabGate({
    required this.active,
    required this.builder,
  });

  final bool active;
  final WidgetBuilder builder;

  @override
  State<_ActiveTabGate> createState() => _ActiveTabGateState();
}

class _ActiveTabGateState extends State<_ActiveTabGate> {
  Widget? _cachedChild;
  MediaQueryData? _cachedMediaQuery;

  @override
  Widget build(BuildContext context) {
    if (widget.active) {
      // Freeze MediaQuery for offstage tabs so hiding BottomAppBar in Assistant mode never rebuilds hidden tabs.
      _cachedMediaQuery = MediaQuery.of(context);
      _cachedChild = widget.builder(context);
    }
    if (_cachedChild == null) {
      return const SizedBox.shrink();
    }
    return MediaQuery(
      data: _cachedMediaQuery!,
      child: _cachedChild!,
    );
  }
}

class _FlatNavItem extends StatelessWidget {
  const _FlatNavItem({
    required this.itemKey,
    required this.icon,
    required this.selectedIcon,
    required this.label,
    required this.selected,
    required this.onTap,
    this.badgeCount = 0,
  });

  final Key itemKey;
  final IconData icon;
  final IconData selectedIcon;
  final String label;
  final bool selected;
  final VoidCallback onTap;
  final int badgeCount;

  @override
  Widget build(BuildContext context) {
    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final Color iconColor = selected ? scheme.primary : semantic.mutedText;

    Widget iconWidget = Icon(
      selected ? selectedIcon : icon,
      size: 24,
      color: iconColor,
    );
    if (badgeCount > 0) {
      iconWidget = MediaQuery.withClampedTextScaling(
        minScaleFactor: 0.9,
        maxScaleFactor: 1.05,
        child: Badge(
          label: Text('$badgeCount'),
          child: iconWidget,
        ),
      );
    }

    return Tooltip(
      message: label,
      excludeFromSemantics: true,
      child: Semantics(
        button: true,
        selected: selected,
        label: label,
        child: InkWell(
          key: itemKey,
          onTap: onTap,
          borderRadius: BorderRadius.circular(AegisRadius.md),
          child: ConstrainedBox(
            constraints: const BoxConstraints(minHeight: 48, minWidth: 48),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                iconWidget,
                const SizedBox(height: 4),
                AnimatedContainer(
                  duration: MediaQuery.disableAnimationsOf(context)
                      ? Duration.zero
                      : const Duration(milliseconds: 180),
                  curve: Curves.easeOutCubic,
                  width: selected ? 16 : 0,
                  height: 3,
                  decoration: BoxDecoration(
                    color: selected ? scheme.primary : Colors.transparent,
                    borderRadius: BorderRadius.circular(AegisRadius.pill),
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
