import 'dart:io';
import 'console/steps.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';
import 'package:culsma_console/api/console_api.dart';
import 'package:culsma_console/app.dart';
import 'package:culsma_console/features/layout/interactor/layout_controller.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';
import 'package:culsma_console/features/console/interactor/renderer_interactor.dart';
import 'package:culsma_console/features/console/repository/pending_request_repository.dart';
import 'package:culsma_console/features/console/repository/mutation_repository.dart';

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();
  testWidgets(
    'native files launch through the OS and MCP selects the same native windows',
    (tester) async {
      const origin = String.fromEnvironment('E2E_ORIGIN');
      expect(origin, isNotEmpty);
      final directory = await Directory.systemTemp.createTemp(
        'native-shell-e2e-',
      );
      final api = LocalConsoleApi(
        DesktopConnection(
          Uri.parse(origin),
          'native-shell-console-fixture-only',
        ),
      );
      final layout = LayoutController(api);
      final c = NativeConsoleInteractor(
        api,
        layout,
        mutations: FileConsoleMutationRepository(
          File('${directory.path}/mutations.json'),
        ),
        requests: FilePendingRequestRepository(
          File('${directory.path}/pending.json'),
        ),
      );
      final renderer = NativeRendererInteractor(
        LocalConsoleApi(
          DesktopConnection(
            Uri.parse(origin),
            'native-shell-renderer-fixture-only',
          ),
        ),
        c,
      );
      try {
        await layout.load();
        await c.start();
        await tester.pumpWidget(
          CulsmaConsole(controller: layout, console: c, renderer: renderer),
        );
        await tester.pumpAndSettle();
        expect(c.files.path, '');
        await tester.tap(find.text('README.txt'));
        await tester.pump(const Duration(milliseconds: 400));
        await tester.pumpAndSettle();
        expect(find.text('Native file preview fixture'), findsOneWidget);
        expect(c.windows.where((w) => w.view == 'experiment'), isEmpty);
        final folder = find.byKey(
          const ValueKey('file-entry-installation-examples'),
        );
        await tester.tap(folder);
        await tester.pump(const Duration(milliseconds: 70));
        await tester.tap(folder);
        await tester.pumpAndSettle();
        expect(c.files.path, 'examples');
        final file = find.text('transfer.culs');
        await tester.tap(file);
        await tester.pump(const Duration(milliseconds: 70));
        await tester.tap(file);
        await confirmSimulation(tester, c);
        await until(
          tester,
          c,
          () =>
              c.active?.view == 'experiment' &&
              {
                'running',
                'waiting',
              }.contains(c.runs[c.active?.entityId]?['status']),
        );
        await tester.pump(const Duration(milliseconds: 300));
        await tester.tap(find.text('Pause run'));
        await until(
          tester,
          c,
          () =>
              c.runs[c.active?.entityId]?['status'] == 'paused' &&
              c.controls.receipts[c.active?.entityId]?['status'] == 'applied',
        );
        await tester.pumpAndSettle();
        await tester.tap(find.text('Resume run'));
        await until(
          tester,
          c,
          () =>
              c.runs[c.active?.entityId]?['status'] == 'completed' &&
              c.controls.receipts[c.active?.entityId]?['status'] == 'applied',
        );
        await tester.pumpAndSettle();
        expect(find.textContaining(RegExp(r'100(?:\.0)? µL')), findsWidgets);
        final runId = c.active!.entityId!, runWindow = c.active!;
        await tester.tap(find.byKey(ValueKey('minimize-${runWindow.id}')));
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(ValueKey('task-run:$runId')));
        await tester.pumpAndSettle();
        expect(c.active?.entityId, runId);
        await tester.tap(find.byKey(const ValueKey('launcher-files')));
        await tester.pumpAndSettle();
        await tester.tap(file);
        await tester.pump(const Duration(milliseconds: 70));
        await tester.tap(file);
        await confirmSimulation(tester, c);
        await until(
          tester,
          c,
          () =>
              c.active?.entityId != runId &&
              {
                'running',
                'waiting',
              }.contains(c.runs[c.active?.entityId]?['status']),
        );
        await tester.pump(const Duration(milliseconds: 300));
        await tester.tap(find.text('Cancel run'));
        await until(
          tester,
          c,
          () =>
              c.runs[c.active?.entityId]?['status'] == 'cancelled' &&
              c.controls.receipts[c.active?.entityId]?['status'] == 'applied',
        );
        await tester.pumpAndSettle();
        c.timer?.cancel();
        // Hold a foreground presentation fixture; renderer unit tests cover hidden deferral.
        renderer.visible = true;
        renderer.start();
        // The Python harness now sends open_view through a real MCP subprocess.
        await until(
          tester,
          c,
          () => c.active?.view == 'system_info',
          observe: false,
        );
        await tester.pumpAndSettle();
        expect(
          find.text(
            'Read-only OS records and declared configuration. Hardware presence and physical contents are not detected.',
          ),
          findsOneWidget,
        );
        expect(c.information.error, isNull);
        expect(tester.takeException(), isNull);
        await renderer.close();
        await tester.pumpWidget(const SizedBox());
      } catch (error) {
        // Non-sensitive test diagnostics only; never log connection credentials.
        print(
          'Native E2E state: view=${c.active?.view}, message=${c.message}, runs=${c.runs.map((id, row) => MapEntry(id, {'status': row['status'], 'error': row['error']}))}',
        );
        rethrow;
      } finally {
        c.dispose();
        layout.dispose();
        await directory.delete(recursive: true);
      }
    },
  );
}
