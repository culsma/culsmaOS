import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';

Future<void> until(
  WidgetTester tester,
  NativeConsoleInteractor console,
  bool Function() ready, {
  bool observe = true,
}) async {
  final elapsed = Stopwatch()..start();
  while (elapsed.elapsed < const Duration(seconds: 45)) {
    await tester
        .pump(const Duration(milliseconds: 100))
        .timeout(const Duration(seconds: 5));
    if (observe && !console.busy) {
      await console.refresh().timeout(const Duration(seconds: 10));
    }
    if (ready()) return;
    await Future<void>.delayed(const Duration(milliseconds: 50));
  }
  fail(
    'Native console did not reach expected state: '
    'view=${console.active?.view}, message=${console.message}',
  );
}

/// File opening reviews the snapshot; only this explicit button starts a run.
Future<void> confirmSimulation(
  WidgetTester tester,
  NativeConsoleInteractor console,
) async {
  await until(tester, console, () => !console.checkingRun, observe: false);
  expect(console.active?.view, 'preparation');
  expect(console.launchReview, isNotNull, reason: console.message);
  final confirmation = find.byKey(const Key('confirm-run'));
  await tester.pump(const Duration(milliseconds: 100));
  await tester.ensureVisible(confirmation);
  await tester.tap(confirmation);
  await until(
    tester,
    console,
    () => console.active?.view == 'experiment' && console.pendingStart == null,
    observe: false,
  );
}
