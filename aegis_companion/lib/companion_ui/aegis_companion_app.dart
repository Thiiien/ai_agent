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
import 'package:flutter/scheduler.dart';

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
  bool _isAssistantSheetVisible = false;

  @override
  void initState() {
    super.initState();
    _isAssistantSheetVisible = widget.controller.isAssistantOpen;
    widget.controller.addListener(_onChanged);
  }

  @override
  void didUpdateWidget(covariant _AegisHomeShell oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onChanged);
      widget.controller.addListener(_onChanged);
      _isAssistantSheetVisible = widget.controller.isAssistantOpen;
    }
  }

  @override
  void dispose() {
    widget.controller.removeListener(_onChanged);
    super.dispose();
  }

  void _onChanged() {
    if (mounted) {
      setState(() {
        if (widget.controller.isAssistantOpen) {
          _isAssistantSheetVisible = true;
        }
      });
    }
  }

  void _handleAssistantSheetVisibilityChanged(bool visible) {
    if (_isAssistantSheetVisible == visible || !mounted) {
      return;
    }
    setState(() {
      _isAssistantSheetVisible = visible;
    });
  }

  String _subtitleForTab(int tab) {
    switch (tab) {
      case CompanionController.tabWorkspace:
        return 'Công việc & Phiên';
      case CompanionController.tabAlerts:
        return 'Thông báo & Phê duyệt';
      case CompanionController.tabProfile:
        return 'Cá nhân & Thiết bị';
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

    final int mainTab = controller.activeMainTabIndex;
    final bool isAssistantOpen = controller.isAssistantOpen;
    final bool reduceMotion = MediaQuery.disableAnimationsOf(context);
    final bool isBubbleVisible =
        !isAssistantOpen && (reduceMotion || !_isAssistantSheetVisible);
    final bool online = controller.isCoreOnline;
    final bool liveWs = controller.isRealtimeConnected;
    final int alertsBadgeCount =
        controller.pendingApprovals.length + controller.bridgeAlerts.length;

    return PopScope(
      canPop: !isAssistantOpen,
      onPopInvokedWithResult: (bool didPop, Object? result) {
        if (!didPop && controller.isAssistantOpen) {
          controller.closeAssistant();
        }
      },
      child: Stack(
        children: <Widget>[
          Scaffold(
            // Keep extendBody constant so Scaffold never reparents the IndexedStack body when toggling Assistant.
            extendBody: true,
            resizeToAvoidBottomInset: !isAssistantOpen,
            appBar: AppBar(
              title: Row(
                children: <Widget>[
                  Semantics(
                    key: const Key('core_connection_indicator'),
                    label: online
                        ? (liveWs
                              ? 'Assistant Core trực tuyến (kết nối thời gian thực)'
                              : 'Assistant Core trực tuyến (đang chờ)')
                        : 'Assistant Core ngoại tuyến',
                    child: Tooltip(
                      message: online
                          ? (liveWs
                                ? 'Trực tuyến (thời gian thực)'
                                : 'Trực tuyến (chờ)')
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
                          _subtitleForTab(mainTab),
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
                        index: mainTab,
                        children: <Widget>[
                          _ActiveTabGate(
                            active:
                                !isAssistantOpen &&
                                mainTab == CompanionController.tabHome,
                            visible: mainTab == CompanionController.tabHome,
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
                            active:
                                !isAssistantOpen &&
                                mainTab == CompanionController.tabWorkspace,
                            visible: mainTab == CompanionController.tabWorkspace,
                            builder: (BuildContext context) =>
                                PersonalWorkspaceView(controller: controller),
                          ),
                          _ActiveTabGate(
                            active:
                                !isAssistantOpen &&
                                mainTab == CompanionController.tabAlerts,
                            visible: mainTab == CompanionController.tabAlerts,
                            builder: (BuildContext context) =>
                                NotificationsApprovalsView(controller: controller),
                          ),
                          _ActiveTabGate(
                            active:
                                !isAssistantOpen &&
                                mainTab == CompanionController.tabProfile,
                            visible: mainTab == CompanionController.tabProfile,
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
                        ],
                      ),
                      Positioned.fill(
                        child: _DraggableAssistantBubbleOverlay(
                          visible: isBubbleVisible,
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
            bottomNavigationBar: BottomAppBar(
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
                      selected: mainTab == CompanionController.tabHome,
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
                      selected: mainTab == CompanionController.tabWorkspace,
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
                      selected: mainTab == CompanionController.tabAlerts,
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
                      selected: mainTab == CompanionController.tabProfile,
                      onTap: () => controller.selectTab(
                        CompanionController.tabProfile,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          Positioned.fill(
            child: _AssistantModalBottomSheetOverlay(
              isOpen: isAssistantOpen,
              controller: controller,
              onDismiss: controller.closeAssistant,
              onVisibilityChanged: _handleAssistantSheetVisibilityChanged,
            ),
          ),
        ],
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

  void _finishDrag() {
    if (_isDragging) {
      setState(() {
        _isDragging = false;
      });
    }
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
                  onPanEnd: (_) => _finishDrag(),
                  onPanCancel: _finishDrag,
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

class _AssistantModalBottomSheetOverlay extends StatefulWidget {
  const _AssistantModalBottomSheetOverlay({
    required this.isOpen,
    required this.controller,
    required this.onDismiss,
    required this.onVisibilityChanged,
  });

  final bool isOpen;
  final CompanionController controller;
  final VoidCallback onDismiss;
  final ValueChanged<bool> onVisibilityChanged;

  @override
  State<_AssistantModalBottomSheetOverlay> createState() =>
      _AssistantModalBottomSheetOverlayState();
}

class _AssistantModalBottomSheetOverlayState
    extends State<_AssistantModalBottomSheetOverlay>
    with SingleTickerProviderStateMixin {
  static const double _sheetHeightFraction = 0.88;
  static const double _scrimMaxAlpha = 0.48;
  static const double _dismissFlingVelocity = 700;
  static const double _minInteractiveSheetHeight = 150;
  static const Duration _openDuration = Duration(milliseconds: 260);
  static const Duration _closeDuration = Duration(milliseconds: 220);

  late final AnimationController _animController;
  bool _notifiedVisible = false;

  @override
  void initState() {
    super.initState();
    _notifiedVisible = widget.isOpen;
    _animController = AnimationController(
      vsync: this,
      value: widget.isOpen ? 1.0 : 0.0,
    )..addStatusListener(_handleAnimationStatus);
  }

  void _syncVisibility(bool visible) {
    if (_notifiedVisible == visible) {
      return;
    }
    _notifiedVisible = visible;
    if (SchedulerBinding.instance.schedulerPhase ==
        SchedulerPhase.persistentCallbacks) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _notifiedVisible == visible) {
          widget.onVisibilityChanged(visible);
        }
      });
    } else {
      widget.onVisibilityChanged(visible);
    }
  }

  void _handleAnimationStatus(AnimationStatus status) {
    if (status == AnimationStatus.dismissed &&
        !widget.isOpen &&
        _animController.value == 0.0 &&
        mounted) {
      _syncVisibility(false);
      if (SchedulerBinding.instance.schedulerPhase !=
          SchedulerPhase.persistentCallbacks) {
        setState(() {});
      }
    }
  }

  @override
  void didUpdateWidget(covariant _AssistantModalBottomSheetOverlay oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.isOpen == oldWidget.isOpen) {
      return;
    }
    final bool reduceMotion = MediaQuery.disableAnimationsOf(context);
    if (widget.isOpen) {
      _syncVisibility(true);
      if (reduceMotion) {
        _animController.value = 1.0;
      } else {
        unawaited(
          _animController.animateTo(
            1.0,
            duration: _openDuration,
            curve: Curves.easeOutCubic,
          ),
        );
      }
    } else {
      FocusManager.instance.primaryFocus?.unfocus();
      if (reduceMotion || _animController.value == 0.0) {
        _animController.value = 0.0;
        _syncVisibility(false);
      } else {
        unawaited(
          _animController.animateBack(
            0.0,
            duration: _closeDuration,
            curve: Curves.easeInCubic,
          ),
        );
      }
    }
  }

  @override
  void dispose() {
    _animController.removeStatusListener(_handleAnimationStatus);
    _animController.dispose();
    super.dispose();
  }

  void _snapBackOpen(bool reduceMotion) {
    if (!widget.isOpen) {
      return;
    }
    if (reduceMotion) {
      _animController.value = 1.0;
    } else {
      unawaited(
        _animController.animateTo(
          1.0,
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOutCubic,
        ),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.isOpen && _animController.value == 0.0) {
      return const SizedBox.shrink();
    }

    final ColorScheme scheme = Theme.of(context).colorScheme;
    final AegisSemanticColors semantic = AegisSemanticColors.of(context);
    final double topPadding = MediaQuery.paddingOf(context).top;
    final double keyboardInset = MediaQuery.viewInsetsOf(context).bottom;
    final bool reduceMotion = MediaQuery.disableAnimationsOf(context);

    return BlockSemantics(
      blocking: widget.isOpen,
      child: LayoutBuilder(
        builder: (BuildContext context, BoxConstraints constraints) {
          final double viewportHeight = constraints.maxHeight;
          final double maxAllowedHeight = math.max(
            0.0,
            viewportHeight - topPadding - AegisSpacing.sm,
          );
          final double baseHeight = viewportHeight * _sheetHeightFraction;
          final double desiredHeight =
              keyboardInset > 0 && baseHeight - keyboardInset < 260
                  ? maxAllowedHeight
                  : baseHeight;
          final double sheetHeight = math.min(desiredHeight, maxAllowedHeight);
          final double availableContentHeight = math.max(
            0.0,
            sheetHeight - keyboardInset,
          );

          final Widget sheetBody = Column(
            children: <Widget>[
              GestureDetector(
                key: const Key('assistant_sheet_header'),
                behavior: HitTestBehavior.opaque,
                onVerticalDragUpdate: (DragUpdateDetails details) {
                  if (!widget.isOpen || sheetHeight <= 0) {
                    return;
                  }
                  final double delta =
                      (details.primaryDelta ?? 0.0) / sheetHeight;
                  _animController.value = (_animController.value - delta).clamp(
                    0.0,
                    1.0,
                  );
                },
                onVerticalDragEnd: (DragEndDetails details) {
                  if (!widget.isOpen) {
                    return;
                  }
                  final double draggedPx =
                      (1.0 - _animController.value) * sheetHeight;
                  final double dismissThreshold = math.min(
                    sheetHeight * 0.25,
                    160.0,
                  );
                  final double velocity = details.velocity.pixelsPerSecond.dy;
                  if (draggedPx >= dismissThreshold ||
                      velocity > _dismissFlingVelocity) {
                    widget.onDismiss();
                  } else {
                    _snapBackOpen(reduceMotion);
                  }
                },
                onVerticalDragCancel: () => _snapBackOpen(reduceMotion),
                child: Container(
                  decoration: BoxDecoration(
                    color: scheme.surface,
                    border: Border(
                      bottom: BorderSide(color: semantic.cardBorder, width: 1),
                    ),
                  ),
                  padding: const EdgeInsets.fromLTRB(
                    AegisSpacing.lg,
                    AegisSpacing.sm,
                    AegisSpacing.xs,
                    AegisSpacing.xs,
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Center(
                        child: Container(
                          key: const Key('assistant_sheet_drag_handle'),
                          width: 36,
                          height: 4,
                          margin: const EdgeInsets.only(
                            bottom: AegisSpacing.xs,
                          ),
                          decoration: BoxDecoration(
                            color: scheme.outline,
                            borderRadius: BorderRadius.circular(
                              AegisRadius.pill,
                            ),
                          ),
                        ),
                      ),
                      Row(
                        children: <Widget>[
                          Container(
                            width: 28,
                            height: 28,
                            decoration: BoxDecoration(
                              color: scheme.primaryContainer,
                              borderRadius: BorderRadius.circular(
                                AegisRadius.sm,
                              ),
                            ),
                            child: Icon(
                              Icons.auto_awesome_rounded,
                              size: 16,
                              color: scheme.onPrimaryContainer,
                            ),
                          ),
                          const SizedBox(width: AegisSpacing.sm),
                          Expanded(
                            child: Text(
                              'Trợ lý Aegis',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: Theme.of(context).textTheme.titleMedium
                                  ?.copyWith(fontWeight: FontWeight.w700),
                            ),
                          ),
                          if (!widget.controller.isCoreOnline)
                            Padding(
                              padding: const EdgeInsets.only(
                                right: AegisSpacing.xs,
                              ),
                              child: AegisStatusPill(
                                label: 'Ngoại tuyến',
                                icon: Icons.cloud_off_rounded,
                                backgroundColor: semantic.warningContainer,
                                foregroundColor: semantic.onWarningContainer,
                              ),
                            ),
                          IconButton(
                            key: const Key('assistant_back_button'),
                            tooltip: 'Đóng Trợ lý',
                            onPressed: widget.onDismiss,
                            icon: const Icon(Icons.close_rounded),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
              Expanded(
                child: AssistantChatView(controller: widget.controller),
              ),
            ],
          );

          final Widget sheetContent = IgnorePointer(
            ignoring: !widget.isOpen,
            child: Material(
              color: scheme.surface,
              surfaceTintColor: Colors.transparent,
              elevation: 16,
              shadowColor: scheme.shadow.withValues(alpha: 0.25),
              clipBehavior: Clip.antiAlias,
              shape: const RoundedRectangleBorder(
                borderRadius: BorderRadius.vertical(
                  top: Radius.circular(AegisRadius.lg),
                ),
              ),
              child: Padding(
                padding: EdgeInsets.only(bottom: keyboardInset),
                child: MediaQuery.removePadding(
                  context: context,
                  removeBottom: keyboardInset > 0,
                  child: MediaQuery.removeViewInsets(
                    context: context,
                    removeBottom: true,
                    child: availableContentHeight < _minInteractiveSheetHeight
                        // Keep composer anchored above keyboard on very short landscape viewports without overflow.
                        ? SingleChildScrollView(
                            reverse: true,
                            child: SizedBox(
                              height: _minInteractiveSheetHeight,
                              child: sheetBody,
                            ),
                          )
                        : sheetBody,
                  ),
                ),
              ),
            ),
          );

          return AnimatedBuilder(
            animation: _animController,
            child: sheetContent,
            builder: (BuildContext context, Widget? child) {
              final double progress = _animController.value.clamp(0.0, 1.0);
              final double translateY = (1.0 - progress) * sheetHeight;
              final double exposedScrimHeight = math.max(
                0.0,
                viewportHeight - sheetHeight + translateY,
              );

              return Stack(
                children: <Widget>[
                  Positioned.fill(
                    child: AbsorbPointer(
                      child: ColoredBox(
                        color: scheme.scrim.withValues(
                          alpha: _scrimMaxAlpha * progress,
                        ),
                      ),
                    ),
                  ),
                  if (exposedScrimHeight > 0)
                    Positioned(
                      left: 0,
                      right: 0,
                      top: 0,
                      height: exposedScrimHeight,
                      child: Semantics(
                        button: true,
                        label: 'Đóng Trợ lý Aegis',
                        child: GestureDetector(
                          key: const Key('assistant_sheet_scrim'),
                          behavior: HitTestBehavior.opaque,
                          onTap: widget.isOpen ? widget.onDismiss : null,
                          child: const SizedBox.expand(),
                        ),
                      ),
                    ),
                  Align(
                    alignment: Alignment.bottomCenter,
                    child: Transform.translate(
                      offset: Offset(0, translateY),
                      child: SizedBox(
                        key: const Key('assistant_modal_sheet'),
                        width: double.infinity,
                        height: sheetHeight,
                        child: child,
                      ),
                    ),
                  ),
                ],
              );
            },
          );
        },
      ),
    );
  }
}

class _ActiveTabGate extends StatefulWidget {
  const _ActiveTabGate({
    required this.active,
    required this.visible,
    required this.builder,
  });

  final bool active;
  final bool visible;
  final WidgetBuilder builder;

  @override
  State<_ActiveTabGate> createState() => _ActiveTabGateState();
}

class _ActiveTabGateState extends State<_ActiveTabGate> {
  Widget? _cachedChild;
  MediaQueryData? _cachedMediaQuery;

  @override
  Widget build(BuildContext context) {
    if (widget.active || (widget.visible && _cachedChild == null)) {
      // Freeze MediaQuery for offstage tabs and for the tab behind the modal Assistant sheet.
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
