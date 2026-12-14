import 'dart:io';
import 'console/steps.dart';
import 'dart:ui' show PointerDeviceKind;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:culsma_console/api/console_api.dart';
import 'package:culsma_console/app.dart';
import 'package:culsma_console/features/layout/interactor/layout_controller.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';
import 'package:culsma_console/features/console/repository/pending_request_repository.dart';
import 'package:culsma_console/features/console/repository/mutation_repository.dart';

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();
  testWidgets('native installation file navigation, preview and execution', (
    tester,
  ) async {
    final temporary = await Directory.systemTemp.createTemp(
      'files-e2e-records-',
    );
    final api = LocalConsoleApi(
      DesktopConnection(
        Uri.parse(const String.fromEnvironment('E2E_ORIGIN')),
        'native-files-fixture-only',
      ),
    );
    final layout = LayoutController(api);
    final c = NativeConsoleInteractor(
      api,
      layout,
      requests: FilePendingRequestRepository(
        File('${temporary.path}/pending.json'),
      ),
      mutations: FileConsoleMutationRepository(
        File('${temporary.path}/mutation.json'),
      ),
    );
    try {
      await c.refresh();
      expect(c.files.root, 'installation');
      await tester.pumpWidget(CulsmaConsole(controller: layout, console: c));
      await tester.pumpAndSettle();
      await tester.tap(find.text('README.txt'));
      await tester.pump(const Duration(milliseconds: 400));
      await tester.pumpAndSettle();
      expect(find.text('Native installation preview'), findsOneWidget);
      expect(c.runs, isEmpty);
      final mouse = await tester.createGesture(kind: PointerDeviceKind.mouse);
      await mouse.addPointer(
        location: tester.getCenter(find.byKey(const Key('files-refresh'))),
      );
      await tester.pump(const Duration(milliseconds: 800));
      await mouse.moveTo(
        tester.getCenter(find.byKey(const Key('launcher-workstation'))),
      );
      await tester.pump(const Duration(milliseconds: 800));
      await mouse.moveTo(
        tester.getCenter(find.byKey(const Key('launcher-files'))),
      );
      await tester.pump(const Duration(milliseconds: 800));
      final folder = find.byKey(
        const ValueKey('file-entry-installation-examples'),
      );
      await tester.tap(folder);
      await tester.pump(const Duration(milliseconds: 60));
      await tester.tap(folder);
      await tester.pumpAndSettle();
      expect(c.files.path, 'examples');
      await mouse.moveTo(tester.getCenter(find.byKey(const Key('files-up'))));
      await tester.pump(const Duration(milliseconds: 800));
      await mouse.moveTo(tester.getCenter(find.byKey(const Key('files-back'))));
      await tester.pump(const Duration(milliseconds: 800));
      final file = find.byKey(
        const ValueKey('file-entry-installation-examples/transfer.culs'),
      );
      await tester.tap(file);
      await tester.pump(const Duration(milliseconds: 60));
      await tester.tap(file);
      await confirmSimulation(tester, c);
      for (var i = 0; i < 100; i++) {
        await tester.pump(const Duration(milliseconds: 100));
        await Future<void>.delayed(const Duration(milliseconds: 50));
        if (!c.busy) await c.refresh();
        if (c.runs[c.active?.entityId]?['status'] == 'completed') break;
      }
      await tester.pumpAndSettle();
      expect(c.active?.view, 'experiment');
      expect(
        c.runs[c.active?.entityId]?['status'],
        'completed',
        reason: c.message,
      );
      expect(find.textContaining(RegExp(r'100(?:\.0)? µL')), findsWidgets);
      final completedId = c.active!.entityId!;
      await tester.tap(find.byKey(ValueKey('close-run:$completedId')));
      await tester.pumpAndSettle();
      // The same virtual system keeps its stock between runs. A preview must
      // reject the empty rack without starting a second job or replenishing it.
      final blocked = await api.command('/api/v1/programs', {
        'action': 'preview',
        'program_id': 'examples/transfer.culs',
        'source_scope': 'installation',
      });
      expect(blocked['preparation']['status'], 'blocked');
      expect(blocked['preparation']['device_check']['status'], 'rejected');
      const statePath = '/api/v1/workspace/state';
      final empty = await api.command(statePath, {'action': 'read'});
      expect(empty['supplies']['tips']['available_count'], 0);
      final refill = await api.command(statePath, {
        'action': 'update',
        'request_id': 'native-files-second-load',
        'resource_id': 'tips',
        'available_positions': ['1', '2'],
      });
      expect(refill['status'], 'applied');
      await tester.tap(file);
      await tester.pump(const Duration(milliseconds: 60));
      await tester.tap(file);
      await confirmSimulation(tester, c);
      for (var i = 0; i < 100; i++) {
        await tester.pump(const Duration(milliseconds: 100));
        await Future<void>.delayed(const Duration(milliseconds: 50));
        if (!c.busy) await c.refresh();
        if (c.active?.entityId != completedId &&
            c.runs[c.active?.entityId]?['status'] == 'completed')
          break;
      }
      await tester.pumpAndSettle();
      expect(c.active?.entityId, isNot(completedId));
      expect(
        c.runs[c.active?.entityId]?['status'],
        'completed',
        reason: c.message,
      );
      expect(find.text('More tips are needed'), findsNothing);
      expect(find.text('Simulation completed'), findsWidgets);
      expect(find.textContaining('BATCH_PREPARATION_REJECTED'), findsNothing);
      expect(find.textContaining('semantic steps'), findsNothing);
      final after = await api.command(statePath, {'action': 'read'});
      expect(after['supplies']['tips']['available_count'], 0);
      await tester.tap(find.byKey(ValueKey('close-run:${c.active!.entityId!}')));
      await tester.pumpAndSettle();
      expect(file, findsOneWidget);
      expect(tester.takeException(), isNull);
      await mouse.removePointer();
      await tester.pumpWidget(const SizedBox());
    } finally {
      c.dispose();
      layout.dispose();
      await temporary.delete(recursive: true);
    }
  });
}
