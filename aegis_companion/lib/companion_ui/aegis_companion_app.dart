import 'dart:async';

import 'package:aegis_companion/companion_core/companion_core.dart';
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
      theme: ThemeData(
        colorSchemeSeed: Colors.indigo,
        useMaterial3: true,
      ),
      home: _buildHome(),
    );
  }

  Widget _buildHome() {
    if (!widget.controller.initialized) {
      return const Scaffold(
        body: Center(child: CircularProgressIndicator()),
      );
    }
    if (!widget.controller.isPaired) {
      return PairingScreen(controller: widget.controller);
    }

    final int tab = widget.controller.selectedTabIndex;
    return Scaffold(
      appBar: AppBar(
        title: const Text('Aegis — Trợ lý Cá nhân'),
      ),
      body: Column(
        children: <Widget>[
          if (!widget.controller.isCoreOnline)
            Container(
              key: const Key('offline_status_banner'),
              width: double.infinity,
              color: Colors.amber.shade100,
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              child: Row(
                children: <Widget>[
                  const Icon(Icons.cloud_off, size: 18),
                  const SizedBox(width: 8),
                  const Expanded(
                    child: Text(
                      'Assistant Core tạm thời ngoại tuyến — vui lòng kiểm tra Wi-Fi LAN / VPN.',
                    ),
                  ),
                  TextButton(
                    key: const Key('offline_retry_button'),
                    onPressed: () => widget.controller.refreshWorkspace(),
                    child: const Text('Thử lại'),
                  ),
                ],
              ),
            ),
          Expanded(
            child: IndexedStack(
              index: tab,
              children: <Widget>[
                AssistantChatView(controller: widget.controller),
                PersonalWorkspaceView(controller: widget.controller),
                ConnectionsExtensionsView(controller: widget.controller),
              ],
            ),
          ),
        ],
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: widget.controller.selectTab,
        destinations: <NavigationDestination>[
          const NavigationDestination(
            icon: Icon(Icons.chat_bubble_outline),
            selectedIcon: Icon(Icons.chat_bubble),
            label: 'Trợ lý',
          ),
          NavigationDestination(
            icon: Badge(
              isLabelVisible: widget.controller.pendingApprovals.isNotEmpty,
              label: Text('${widget.controller.pendingApprovals.length}'),
              child: const Icon(Icons.checklist_outlined),
            ),
            selectedIcon: Badge(
              isLabelVisible: widget.controller.pendingApprovals.isNotEmpty,
              label: Text('${widget.controller.pendingApprovals.length}'),
              child: const Icon(Icons.checklist),
            ),
            label: 'Không gian Cá nhân',
          ),
          const NavigationDestination(
            icon: Icon(Icons.extension_outlined),
            selectedIcon: Icon(Icons.extension),
            label: 'Kết nối & Tiện ích',
          ),
        ],
      ),
    );
  }
}
