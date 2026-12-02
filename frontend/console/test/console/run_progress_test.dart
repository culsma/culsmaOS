import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/features/console/model/run_progress.dart';
import 'package:culsma_console/features/console/view/run_progress_panel.dart';

// Record shape from installed Hamilton batch execution: one root attempt and
// later member receipts. Rendering needs no substitute HTTP or device backend.
const pendingBatch = <String, dynamic>{
  'status': 'waiting',
  'execution_evidence': {
    'attempts': [
      {
        'context': {
          'description': {'operation_kind': 'execution_batch'},
        },
        'evidence': null,
      },
    ],
  },
};
void main() {
  const observedRun = <String, dynamic>{
    'status': 'waiting',
    'run_progress': {
      'title': '6/12 · Centrifuge',
      'message':
          'Showing the latest device report; no later action is confirmed.',
      'current_step': '6/12 · Centrifuge',
      'program_step': 'Water route: agit (line 14)',
      'last_completed_step': '5/12 · Move plate',
      'device_action': 'BioNex HiG : SpinAndWait',
      'action_state': 'start',
      'observed_at': '2026-12-02T12:00:05+00:00',
      'busy': true,
      'step_label': 'Step 6 of 12',
      'scope': 'Current device sequence',
      'fraction': 5 / 12,
      'completed_count': 5,
      'statement':
          'agit(sample=process_wells, mode=centrifuge, drive=1200g, duration=10s);',
      'statement_line': 14,
    },
  };
  testWidgets(
    'observed steps survive refresh and terminal state stops spinner',
    (tester) async {
      Future<void> show(Map run) => tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: NativeRunProgressPanel(run: run)),
        ),
      );
      await show(observedRun);
      expect(find.text('Step 6 of 12'), findsOneWidget);
      expect(
        tester
            .widget<LinearProgressIndicator>(
              find.byType(LinearProgressIndicator),
            )
            .value,
        5 / 12,
      );
      expect(find.textContaining('agit(sample='), findsOneWidget);
      expect(find.text('5 completed'), findsOneWidget);
      await show({...observedRun});
      expect(find.text('Step 6 of 12'), findsOneWidget);
      await show({
        'status': 'needs_reconciliation',
        'run_progress': {
          ...observedRun['run_progress'] as Map,
          'title': 'Review required',
          'busy': false,
        },
      });
      expect(find.text('Review required'), findsOneWidget);
      expect(
        tester
            .widget<LinearProgressIndicator>(
              find.byType(LinearProgressIndicator),
            )
            .value,
        5 / 12,
      );
    },
  );
  for (final width in [390.0, 1100.0]) {
    testWidgets('observed progress golden $width', (tester) async {
      tester.view.physicalSize = Size(width, 420);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData(fontFamily: 'Console'),
          home: const Scaffold(
            body: RepaintBoundary(
              key: Key('observed-progress-golden'),
              child: Padding(
                padding: EdgeInsets.all(12),
                child: NativeRunProgressPanel(run: observedRun),
              ),
            ),
          ),
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
      await expectLater(
        find.byKey(const Key('observed-progress-golden')),
        matchesGoldenFile(
          '../goldens/run-progress-observed-${width.toInt()}.png',
        ),
      );
      await tester.pumpWidget(const SizedBox());
    });
  }
  setUpAll(() async {
    await (FontLoader(
      'Code',
    )..addFont(rootBundle.load('assets/fonts/RobotoMono.ttf'))).load();
    await (FontLoader('Console')
          ..addFont(rootBundle.load('assets/fonts/Roboto-Regular.ttf'))
          ..addFont(rootBundle.load('assets/fonts/Roboto-Medium.ttf')))
        .load();
  });
  test('queued, submitted and running states provide truthful progress', () {
    for (final status in ['ready', 'queued', 'preparing']) {
      expect(
        NativeRunProgress.fromRun({'status': status})!.title,
        'Preparing the experiment…',
      );
    }
    expect(
      NativeRunProgress.fromRun(pendingBatch)!.title,
      'Waiting for execution to finish',
    );
    expect(
      NativeRunProgress.fromRun({'status': 'running'})!.title,
      'Experiment in progress…',
    );
    expect(
      NativeRunProgress.fromRun({'status': 'waiting'})!.title,
      'Experiment in progress…',
    );
  });
  test(
    'stopped, loading and uncertain runs never display ongoing progress',
    () {
      for (final status in [
        'completed',
        'failed',
        'rejected',
        'cancelled',
        'paused',
        'awaiting_setup',
        'needs_reconciliation',
        'reconciliation_required',
        'unknown',
      ]) {
        expect(
          NativeRunProgress.fromRun({...pendingBatch, 'status': status}),
          isNull,
          reason: status,
        );
      }
    },
  );
  testWidgets(
    'batch progress is indeterminate and disappears when result arrives',
    (tester) async {
      Future<void> show(Map run) => tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: NativeRunProgressPanel(run: run)),
        ),
      );
      await show(pendingBatch);
      expect(find.text('Waiting for execution to finish'), findsOneWidget);
      expect(
        tester
            .widget<LinearProgressIndicator>(
              find.byType(LinearProgressIndicator),
            )
            .value,
        isNull,
      );
      await tester.pump(const Duration(seconds: 2));
      expect(find.byType(LinearProgressIndicator), findsOneWidget);
      await show({...pendingBatch, 'status': 'completed'});
      expect(find.byType(LinearProgressIndicator), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
  for (final width in [390.0, 1100.0]) {
    testWidgets('progress golden $width', (tester) async {
      tester.view.physicalSize = Size(width, 260);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(
        MaterialApp(
          theme: ThemeData(fontFamily: 'Console'),
          home: Scaffold(
            body: RepaintBoundary(
              key: const Key('progress-golden'),
              child: const Padding(
                padding: EdgeInsets.all(12),
                child: NativeRunProgressPanel(run: pendingBatch),
              ),
            ),
          ),
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
      await expectLater(
        find.byKey(const Key('progress-golden')),
        matchesGoldenFile('../goldens/run-progress-${width.toInt()}.png'),
      );
      await tester.pumpWidget(const SizedBox());
    });
  }
}
