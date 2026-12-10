import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/api/console_api.dart';
import 'package:culsma_console/features/console/interactor/supply_interactor.dart';
import 'package:culsma_console/features/console/repository/mutation_repository.dart';

// Run by tools/test_workspace_state_ui.py against a disposable local OS resident.
void main() {
  const origin = String.fromEnvironment('WORKSPACE_UI_ORIGIN');
  test(
    'real HTTP: recorded stock -> empty -> partial refill -> persisted receipt',
    () async {
      final directory = await Directory.systemTemp.createTemp(
        'workspace-http-',
      );
      final api = LocalConsoleApi(
        DesktopConnection(Uri.parse(origin), 'workspace-ui-fixture-only'),
      );
      final c = NativeSupplyInteractor(
        api,
        FileConsoleMutationRepository(File('${directory.path}/pending.json')),
      );
      try {
        await c.refresh();
        expect(c.error, isNull);
        expect(c.supported, true);
        c.open('tips');
        c.selectAll(false);
        c.acknowledge(true);
        await c.apply();
        expect(c.error, isNull);
        expect(c.data!['available_count'], 0);
        c.open('tips');
        c.selectAll(false);
        c.choose('5', true);
        c.choose('6', true);
        c.choose('7', true);
        c.choose('8', true);
        c.acknowledge(true);
        await c.apply();
        expect(c.error, isNull);
        expect(c.pending, isNull);
        expect(c.data!['available_count'], 4);
        final history = c.data!['history'] as List;
        expect(history.length, 2);
        expect(history.first['positions'], isEmpty);
        expect(history.last['positions'], ['5', '6', '7', '8']);
        final reopened = NativeSupplyInteractor(
          api,
          FileConsoleMutationRepository(File('${directory.path}/pending.json')),
        );
        await reopened.restore();
        await reopened.refresh();
        expect(reopened.pending, isNull);
        expect(reopened.data!['available_count'], 4);
        reopened.dispose();
      } finally {
        c.dispose();
        api.close();
        await directory.delete(recursive: true);
      }
    },
    skip: origin.isEmpty ? 'Requires isolated OS runner' : false,
  );
}
