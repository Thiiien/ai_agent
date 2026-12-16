import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  List<File> listDartFiles(Directory dir) {
    if (!dir.existsSync()) {
      return const <File>[];
    }
    return dir
        .listSync(recursive: true)
        .whereType<File>()
        .where((File f) => f.path.endsWith('.dart'))
        .toList();
  }

  test(
    'companion_core is 100% pure Dart with zero Flutter, UI, MethodChannel, or OS branching',
    () {
      final Directory coreDir = Directory('lib/companion_core');
      expect(
        coreDir.existsSync(),
        isTrue,
        reason: 'lib/companion_core directory must exist',
      );

      final List<File> coreFiles = listDartFiles(coreDir);
      expect(
        coreFiles,
        isNotEmpty,
        reason: 'lib/companion_core must contain Dart source files',
      );

      final List<RegExp> forbiddenInCore = <RegExp>[
        RegExp(r'package:flutter/'),
        RegExp(r'dart:ui'),
        RegExp(r'\bMethodChannel\b'),
        RegExp(r'\bEventChannel\b'),
        RegExp(r'\bPlatform\.is'),
        RegExp(r'\bPlatform\.operatingSystem\b'),
        RegExp(r'companion_ui/'),
        RegExp(r'platform_adapters/'),
      ];

      for (final File file in coreFiles) {
        final String source = file.readAsStringSync();
        for (final RegExp pattern in forbiddenInCore) {
          expect(
            pattern.hasMatch(source),
            isFalse,
            reason:
                'Forbidden dependency "${pattern.pattern}" found in ${file.path}',
          );
        }
      }
    },
  );

  test(
    'companion_ui has zero MethodChannel, OS branching, platform_adapters imports, or hardcoded Smart Home tabs',
    () {
      final Directory uiDir = Directory('lib/companion_ui');
      expect(
        uiDir.existsSync(),
        isTrue,
        reason: 'lib/companion_ui directory must exist',
      );

      final List<File> uiFiles = listDartFiles(uiDir);
      expect(
        uiFiles,
        isNotEmpty,
        reason: 'lib/companion_ui must contain Dart source files',
      );

      final List<RegExp> forbiddenInUi = <RegExp>[
        RegExp(r'\bMethodChannel\b'),
        RegExp(r'\bEventChannel\b'),
        RegExp(r'\bPlatform\.is'),
        RegExp(r'\bPlatform\.operatingSystem\b'),
        RegExp(r"import\s+'dart:io'"),
        RegExp(r'import\s+"dart:io"'),
        RegExp(r'platform_adapters/'),
        RegExp(r'Home Assistant', caseSensitive: false),
        RegExp(r'Nhà thông minh', caseSensitive: false),
        RegExp(r'Smart Home', caseSensitive: false),
      ];

      for (final File file in uiFiles) {
        final String source = file.readAsStringSync();
        for (final RegExp pattern in forbiddenInUi) {
          expect(
            pattern.hasMatch(source),
            isFalse,
            reason:
                'Forbidden dependency "${pattern.pattern}" found in ${file.path}',
          );
        }
      }

      final Directory adaptersDir = Directory('lib/platform_adapters');
      expect(
        adaptersDir.existsSync(),
        isTrue,
        reason: 'lib/platform_adapters directory must exist',
      );
      expect(
        listDartFiles(adaptersDir),
        isNotEmpty,
        reason: 'lib/platform_adapters must contain Dart source files',
      );
    },
  );
}
