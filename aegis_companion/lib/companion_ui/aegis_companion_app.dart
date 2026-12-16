import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
import 'package:aegis_companion/companion_ui/aegis_theme.dart';
import 'package:aegis_companion/companion_ui/assistant_chat_view.dart';
import 'package:aegis_companion/companion_ui/connections_extensions_view.dart';
import 'package:aegis_companion/companion_ui/pairing_screen.dart';
import 'package:aegis_companion/companion_ui/personal_workspace_view.dart';
import 'package:flutter/material.dart';

class AegisCompanionApp extends StatefulWidget {
  const AegisCompanionApp({
    super.key,
    required this.controller,
    this.initialLink,
  });

  final CompanionController controller;
  final String? initialLink;

  @override
  State<AegisCompanionApp> createState() => _AegisCompanionAppState();
}

class _AegisCompanionAppState extends State<AegisCompanionApp>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    widget.controller.addListener(_onChanged);
    unawaited(widget.controller.setAppForegroundState(true));
    unawaited(widget.controller.initialize(initialLink: widget.initialLink));
  }

  @override
  void didUpdateWidget(covariant AegisCompanionApp oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onChanged);
      unawaited(oldWidget.controller.setAppForegroundState(false));
      widget.controller.addListener(_onChanged);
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
    widget.controller.removeListener(_onChanged);
    unawaited(widget.controller.setAppForegroundState(false));
    super.dispose();
  }

  void _onChanged() {
    if (mounted) {
      setState(() {});
    }
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Aegis',
      debugShowCheckedModeBanner: false,
      theme: AegisTheme.light(),
      darkTheme: AegisTheme.dark(),
      themeMode: ThemeMode.system,
      home: _AegisHomeShell(controller: widget.controller),
    );
  }
}

class _AegisHomeShell extends StatelessWidget {
  const _AegisHomeShell({required this.controller});

  final CompanionController controller;

  @override
  Widget build(BuildContext context) {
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
    final bool online = controller.isCoreOnline;
    final bool liveWs = controller.isRealtimeConnected;

    return Scaffold(
      appBar: AppBar(
        title: Row(
          children: <Widget>[
            ExcludeSemantics(
              child: Container(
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
                    controller.credentials?.userId.isNotEmpty == true
                        ? 'Trợ lý Cá nhân • ${controller.credentials!.userId}'
                        : 'Trợ lý Cá nhân',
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
          Padding(
            padding: const EdgeInsets.only(right: AegisSpacing.xs),
            child: AegisStatusPill(
              label: online
                  ? (liveWs ? 'Trực tuyến' : 'Chờ')
                  : 'Ngoại tuyến',
              icon: online
                  ? (liveWs ? Icons.bolt_rounded : Icons.check_circle_outline)
                  : Icons.cloud_off_rounded,
              backgroundColor: online
                  ? semantic.successContainer
                  : semantic.warningContainer,
              foregroundColor: online
                  ? semantic.onSuccessContainer
                  : semantic.onWarningContainer,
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
            child: IndexedStack(
              index: tab,
              children: <Widget>[
                AssistantChatView(controller: controller),
                PersonalWorkspaceView(controller: controller),
                ConnectionsExtensionsView(controller: controller),
              ],
            ),
          ),
        ],
      ),
      bottomNavigationBar: MediaQuery(
        data: MediaQuery.of(context).copyWith(
          textScaler: MediaQuery.textScalerOf(
            context,
          ).clamp(minScaleFactor: 0.9, maxScaleFactor: 1.05),
        ),
        child: Container(
          decoration: BoxDecoration(
            border: Border(
              top: BorderSide(color: semantic.cardBorder, width: 1),
            ),
          ),
          child: NavigationBar(
            selectedIndex: tab,
            onDestinationSelected: controller.selectTab,
            destinations: <NavigationDestination>[
              const NavigationDestination(
                icon: Icon(Icons.chat_bubble_outline_rounded),
                selectedIcon: Icon(Icons.chat_bubble_rounded),
                label: 'Trợ lý',
              ),
              NavigationDestination(
                icon: Badge(
                  isLabelVisible: controller.pendingApprovals.isNotEmpty,
                  label: Text('${controller.pendingApprovals.length}'),
                  child: const Icon(Icons.checklist_rounded),
                ),
                selectedIcon: Badge(
                  isLabelVisible: controller.pendingApprovals.isNotEmpty,
                  label: Text('${controller.pendingApprovals.length}'),
                  child: const Icon(Icons.checklist_rounded),
                ),
                label: 'Không gian Cá nhân',
              ),
              NavigationDestination(
                icon: Badge(
                  isLabelVisible: controller.bridgeAlerts.isNotEmpty,
                  smallSize: 8,
                  child: const Icon(Icons.hub_outlined),
                ),
                selectedIcon: Badge(
                  isLabelVisible: controller.bridgeAlerts.isNotEmpty,
                  smallSize: 8,
                  child: const Icon(Icons.hub_rounded),
                ),
                label: 'Kết nối & Tiện ích',
              ),
            ],
          ),
        ),
      ),
    );
  }
}
