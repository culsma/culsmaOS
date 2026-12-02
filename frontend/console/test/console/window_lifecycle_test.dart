import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/app.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';
import 'package:culsma_console/features/console/interactor/renderer_interactor.dart';
import 'package:culsma_console/features/console/interactor/window_lifecycle_interactor.dart';
import 'package:culsma_console/features/console/model/console_model.dart';
import '../layout/fixture.dart';
import 'fixture.dart';

class WindowRunFixtureApi extends NativeConsoleFixtureApi {
  final records = <String, Map<String, dynamic>>{};

  @override
  Future<Map<String, dynamic>> read(String path) async {
    if (path.startsWith('/api/v1/runs/')) {
      return records[Uri.decodeComponent(path.split('/').last)]!;
    }
    return super.read(path);
  }

  @override
  Future<Map<String, dynamic>> command(
    String path,
    Map<String, dynamic> body,
  ) async {
    final response = await super.command(path, body);
    if (path == '/api/v1/programs' && body['action'] == 'start') {
      final id = 'run-$startCount';
      records[id] = {'run_id': id, 'status': 'running'};
      return {'run': records[id]};
    }
    return response;
  }
}

void main() {
  setUpAll(() async {
    await (FontLoader('Console')
          ..addFont(rootBundle.load('assets/fonts/Roboto-Regular.ttf'))
          ..addFont(rootBundle.load('assets/fonts/Roboto-Medium.ttf')))
        .load();
    await (FontLoader(
      'MaterialIcons',
    )..addFont(rootBundle.load('fonts/MaterialIcons-Regular.otf'))).load();
  });
  test(
    'only resolved results fold; failure and reconciliation stay visible',
    () {
      final lifecycle = NativeWindowLifecycleInteractor();
      for (final status in ['completed', 'cancelled', 'rejected']) {
        expect(lifecycle.isFinishedResult({'status': status}), true);
      }
      for (final status in [
        'running',
        'paused',
        'cancel_requested',
        'needs_reconciliation',
        'failed',
      ]) {
        expect(lifecycle.isFinishedResult({'status': status}), false);
      }
      expect(lifecycle.isFinishedResult(null), false);
      expect(lifecycle.observeFinishedRun('one', {'status': 'running'}), false);
      expect(
        lifecycle.observeFinishedRun('one', {'status': 'completed'}),
        true,
      );
      expect(
        lifecycle.observeFinishedRun('one', {'status': 'completed'}),
        false,
      );
      expect(
        lifecycle.observeFinishedRun('two', {'status': 'completed'}),
        true,
      );
    },
  );

  test('folding keeps active results, edits and protected run windows', () {
    final lifecycle = NativeWindowLifecycleInteractor();
    final windows = [
      for (final id in ['old', 'current', 'protected', 'error'])
        ConsoleWindowModel('run:$id', 'experiment', id, id, Rect.zero),
      ConsoleWindowModel(
        'editor:a.culs',
        'editor',
        'Source',
        'a.culs',
        Rect.zero,
      ),
    ];
    lifecycle.foldFinishedResults(
      windows,
      {
        for (final id in ['old', 'current', 'protected'])
          id: {'status': 'completed'},
        'error': {'status': 'failed'},
      },
      keepWindowId: 'run:current',
      canFoldRun: (id) => id != 'protected',
    );
    expect(windows.where((w) => w.minimized).map((w) => w.id), ['run:old']);
  });

  test(
    'file and MCP reopen reuse identities and preserve unsaved source',
    () async {
      final api = WindowRunFixtureApi();
      final layout = LayoutFixture.controller();
      final console = NativeConsoleInteractor(api, layout);
      addTearDown(console.dispose);
      addTearDown(layout.dispose);
      console.openEditor('assay.culs');
      final first = console.active;
      console.editor.edit('assay.culs', 'unsaved source');
      console.openEditor('other.culs');
      console.openEditor('assay.culs');
      expect(identical(console.active, first), true);
      expect(console.editor.document('assay.culs').text, 'unsaved source');
      expect(console.windows.where((w) => w.view == 'editor').length, 2);
      console.editor.document('assay.culs').savedText = 'unsaved source';
      api.records['run-mcp'] = {'run_id': 'run-mcp', 'status': 'running'};
      final result = console.open('experiment', 'run-mcp');
      console.minimize(result);
      for (var i = 0; i < 2; i++) {
        await console.observeActivity({
          'actor': 'automation',
          'phase': 'returned',
          'action': 'run.show',
          'view': 'experiment',
          'target': 'run-mcp',
          'follow': true,
        });
      }
      expect(identical(console.active, result), true);
      expect(result.minimized, false);
      expect(console.windows.where((w) => w.view == 'experiment').length, 1);
      expect(api.startCount, 0);
    },
  );

  test('run-specific pending edits and controls prevent automatic folding', () {
    final layout = LayoutFixture.controller();
    final console = NativeConsoleInteractor(layout.api, layout);
    addTearDown(console.dispose);
    addTearDown(layout.dispose);
    expect(console.canFoldRunWindow('one'), true);
    console.setup.edits['one'] = {'dirty': true};
    expect(console.canFoldRunWindow('one'), false);
    console.setup.edits.clear();
    console.setup.pending['one'] = {};
    expect(console.canFoldRunWindow('one'), false);
    console.setup.pending.clear();
    console.controls.pending['one'] = {};
    expect(console.canFoldRunWindow('one'), false);
    expect(console.canFoldRunWindow('other'), true);
  });

  testWidgets('renderer display requests reuse a restored run window', (
    tester,
  ) async {
    final api = WindowRunFixtureApi();
    final layout = LayoutFixture.controller();
    final console = NativeConsoleInteractor(api, layout);
    final renderer = NativeRendererInteractor(api, console);
    api.records['shown-run'] = {'run_id': 'shown-run', 'status': 'completed'};
    final result = console.open('experiment', 'shown-run');
    console.minimize(result);
    await tester.pumpWidget(
      CulsmaConsole(controller: layout, console: console),
    );
    for (var i = 0; i < 2; i++) {
      final applied = renderer.apply({
        'view': 'experiment',
        'entity_id': 'shown-run',
      });
      await tester.pumpAndSettle();
      expect(await applied, true);
    }
    expect(identical(console.active, result), true);
    expect(console.windows.where((w) => w.view == 'experiment').length, 1);
    expect(result.minimized, false);
    expect(api.startCount, 0);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    await renderer.close();
    console.dispose();
    layout.dispose();
  });

  testWidgets(
    'two runs fold old results and taskbar restores without resubmitting',
    (tester) async {
      tester.view.physicalSize = const Size(1440, 1000);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = WindowRunFixtureApi();
      final layout = LayoutFixture.controller();
      final console = NativeConsoleInteractor(
        api,
        layout,
        requests: MemoryPendingRequestRepository(),
      );
      await console.launch('transfer.culs');
      await console.confirmLaunch();
      final first = console.active!;
      api.records['run-1'] = {
        ...NativeConsoleFixtureApi.completed,
        'run_id': 'run-1',
      };
      await console.refresh();
      expect(first.minimized, false); // Current result remains readable.
      await console.launch('transfer.culs');
      await console.confirmLaunch();
      final second = console.active!;
      expect(first.minimized, true);
      expect(second.entityId, 'run-2');
      expect(console.windows.where((w) => w.view == 'preparation'), isEmpty);
      api.records['run-2'] = {
        ...NativeConsoleFixtureApi.completed,
        'run_id': 'run-2',
      };
      await console.refresh();
      expect(second.minimized, false);
      await tester.pumpWidget(
        RepaintBoundary(
          key: const Key('window-lifecycle-golden'),
          child: CulsmaConsole(controller: layout, console: console),
        ),
      );
      await tester.pumpAndSettle();
      await expectLater(
        find.byKey(const Key('window-lifecycle-golden')),
        matchesGoldenFile('../goldens/window-lifecycle-second-result.png'),
      );
      await tester.tap(find.byKey(const ValueKey('task-run:run-1')));
      await tester.pumpAndSettle();
      expect(identical(console.active, first), true);
      await console.refresh();
      await tester.pumpAndSettle();
      expect(
        first.minimized,
        false,
      ); // Polling does not undo explicit restoration.
      expect(console.windows.where((w) => w.view == 'experiment').length, 2);
      expect(api.startCount, 2);
      expect(tester.takeException(), isNull);
      await expectLater(
        find.byKey(const Key('window-lifecycle-golden')),
        matchesGoldenFile('../goldens/window-lifecycle-restored-result.png'),
      );
      await tester.pumpWidget(const SizedBox());
      console.dispose();
      layout.dispose();
    },
  );

  test(
    'background completion folds results without touching dirty editors',
    () async {
      final api = WindowRunFixtureApi();
      final layout = LayoutFixture.controller();
      final console = NativeConsoleInteractor(api, layout);
      addTearDown(console.dispose);
      addTearDown(layout.dispose);
      api.records['background'] = {'run_id': 'background', 'status': 'running'};
      final run = console.open('experiment', 'background');
      await console.refresh();
      console.openEditor('draft.culs');
      console.editor.edit('draft.culs', 'keep my changes');
      final editor = console.active;
      api.records['background'] = {
        'run_id': 'background',
        'status': 'completed',
      };
      await console.refresh();
      expect(run.minimized, true);
      expect(console.active, editor);
      expect(console.editor.document('draft.culs').text, 'keep my changes');
      expect(api.startCount, 0);
    },
  );
}
