import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/api/console_api.dart';
import 'package:culsma_console/features/console/interactor/supply_interactor.dart';
import 'package:culsma_console/features/console/interactor/workspace_state_interactor.dart';
import 'package:culsma_console/features/console/repository/mutation_repository.dart';
import 'package:culsma_console/features/console/view/supply_panel.dart';
import 'package:culsma_console/features/console/view/position_dialog.dart';
import 'package:culsma_console/app.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';
import '../layout/fixture.dart';
import 'fixture.dart';
import 'mutation_fixture.dart';

class WorkspaceApi extends NativeConsoleFixtureApi {
  final updates = <Map<String, dynamic>>[];
  final receipts = <String, Map<String, dynamic>>{};
  bool lost = false, reject = false, statusUnavailable = false;
  String mode = 'physical';
  final locations = <String, String>{'plate': 'E4'};
  final racks = <String, dynamic>{
    'box-50': {
      'position_choices': ['1', '2'],
      'available_count': 1,
      'used_count': 1,
      'history': [],
    },
    'box-300': {
      'position_choices': ['A', 'B'],
      'available_count': 2,
      'used_count': 0,
      'history': [],
    },
  };
  @override
  Future<Map<String, dynamic>> command(
    String path,
    Map<String, dynamic> body,
  ) async {
    if (path == '/api/v1/consumables' && body['action'] == 'status') {
      return {'request_id': body['request_id'], 'status': 'applied'};
    }
    expect(path, NativeWorkspaceStateInteractor.endpoint);
    if (body['action'] == 'read')
      return {
        'device_id': 'robot',
        'mode': mode,
        'editable': true,
        'stock_editable': true,
        'supplies': racks,
        'positions': Map.of(locations),
        'movable_labware': ['plate'],
        'position_choices': {
          'plate': ['E4', 'E3'],
        },
      };
    if (body['action'] == 'status') {
      if (statusUnavailable) throw const ConsoleApiError('UNAVAILABLE');
      return receipts[body['request_id']]!;
    }
    updates.add(Map.of(body));
    if (reject) throw ConsoleApiError('HOST_CONFIGURATION_BUSY', status: 409);
    if (!receipts.containsKey(body['request_id'])) {
      if (body.containsKey('resource_id')) {
        final row = racks[body['resource_id']];
        row['available_count'] = (body['available_positions'] as List).length;
        row['used_count'] = 0;
        row['current_load'] = {'request_id': body['request_id']};
      } else {
        locations.addAll(Map<String, String>.from(body['labware_positions']));
      }
      receipts[body['request_id']] = {
        'request_id': body['request_id'],
        'status': 'applied',
      };
    }
    if (lost) throw ConsoleApiError('UNKNOWN', responseUnknown: true);
    return receipts[body['request_id']]!;
  }
}

class PanelApi extends MutationFixtureApi {
  final workspace = WorkspaceApi();
  PanelApi() {
    workspace.locations
      ..clear()
      ..addAll({'sample-plate': 'E4'});
  }
  @override
  Future<Map<String, dynamic>> command(
    String path,
    Map<String, dynamic> body,
  ) async {
    if (path == NativeWorkspaceStateInteractor.endpoint) {
      final value = await workspace.command(path, body);
      if (body['action'] == 'read')
        return {
          ...value,
          'movable_labware': ['sample-plate'],
          'position_choices': {
            'sample-plate': ['E4', 'E3'],
          },
        };
      return value;
    }
    return super.command(path, body);
  }
}

void main() {
  test('explicit retry retains identity after receipt lookup fails', () async {
    final api = WorkspaceApi()
      ..lost = true
      ..statusUnavailable = true;
    final store = MemoryConsoleMutationRepository();
    final state = NativeWorkspaceStateInteractor(api, store);
    await state.refresh();
    await state.update({
      'resource_id': 'box-50',
      'available_positions': ['2'],
    });
    final identity = state.pending!['request_id'];
    expect(store.values['workspace-state']!['request_id'], identity);
    api.lost = false;
    api.statusUnavailable = false;
    await state.retry();
    expect(api.updates.length, 2);
    expect(api.updates.map((r) => r['request_id']).toSet(), {identity});
    expect(api.receipts.length, 1);
    expect(state.pending, isNull);
    expect(store.values, isEmpty);
    state.dispose();
  });

  testWidgets(
    'deck editor opens plate declaration, saves and returns to same editor',
    (tester) async {
      tester.view.physicalSize = const Size(1100, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = PanelApi(), layout = LayoutFixture.controller();
      final c = NativeConsoleInteractor(
        api,
        layout,
        mutations: MemoryConsoleMutationRepository(),
        initialView: 'workstation',
      );
      await c.refresh();
      await tester.pumpWidget(CulsmaConsole(controller: layout, console: c));
      await tester.pumpAndSettle();
      await tester.tap(find.text('sample-plate').first);
      await tester.pumpAndSettle();
      expect(find.text('Edit rack position'), findsOneWidget);
      await tester.tap(find.text('Update plate location…').last);
      await tester.pumpAndSettle();
      expect(c.supplies.state.positionEditing, true);
      await tester.tap(find.byType(DropdownButtonFormField<String>).last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('E3').last);
      await tester.pumpAndSettle();
      await tester.tap(find.byType(CheckboxListTile).last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Save location'));
      await tester.pumpAndSettle();
      expect(api.workspace.locations['sample-plate'], 'E3');
      await tester.tap(find.text('Close').last);
      await tester.pumpAndSettle();
      expect(find.text('Edit rack position'), findsOneWidget);
      expect(c.supplies.state.positionEditing, false);
      expect(api.calls.where((r) => r['action'] == 'apply'), isEmpty);
      await tester.tap(find.text('Cancel'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      c.dispose();
      layout.dispose();
    },
  );

  test(
    'physical multiple boxes, empty declaration and unchanged other inventory',
    () async {
      final api = WorkspaceApi(),
          c = NativeSupplyInteractor(api, MemoryConsoleMutationRepository());
      await c.refresh();
      c.open('box-300');
      expect(c.positions, ['A', 'B']);
      c.selectAll(false);
      c.acknowledge(true);
      expect(c.canApply, true);
      await c.apply();
      expect(api.updates.single['available_positions'], isEmpty);
      expect(api.updates.single['resource_id'], 'box-300');
      expect(api.racks['box-50']['available_count'], 1);
      expect(api.racks['box-300']['available_count'], 0);
      c.open('box-50');
      c.choose('1', false);
      c.acknowledge(true);
      await c.apply();
      expect(api.updates.last['available_positions'], ['2']);
      c.dispose();
    },
  );

  test('mode or box facts changing invalidates an open declaration', () async {
    final api = WorkspaceApi(),
        c = NativeSupplyInteractor(api, MemoryConsoleMutationRepository());
    await c.refresh();
    c.open('box-50');
    c.acknowledge(true);
    api.mode = 'simulation';
    await c.refresh();
    expect(c.canApply, false);
    await c.apply();
    expect(api.updates, isEmpty);
    c.dispose();
  });

  test(
    'lost response reopens by receipt; rejected saves can be corrected; old pending requests remain readable',
    () async {
      final api = WorkspaceApi()..lost = true,
          store = MemoryConsoleMutationRepository();
      final c = NativeWorkspaceStateInteractor(api, store);
      await c.refresh();
      await c.update({
        'labware_positions': {'plate': 'E3'},
      });
      expect(api.updates.length, 1);
      expect(
        c.pending,
        isNull,
      ); // automatic status read confirms the committed receipt
      final saved = api.updates.single;
      await store.save('workspace-state', saved);
      final reopened = NativeWorkspaceStateInteractor(api, store);
      await reopened.restore();
      await reopened.refresh();
      expect(reopened.pending, isNull);
      expect(api.updates.length, 1);
      api.lost = false;
      api.reject = true;
      await reopened.update({
        'labware_positions': {'plate': 'E4'},
      });
      expect(reopened.pending, isNull);
      expect(api.locations['plate'], 'E3');
      await store.save('supplies', {
        'action': 'replace',
        'request_id': 'legacy',
      });
      final legacy = NativeWorkspaceStateInteractor(api, store);
      await legacy.restore();
      await legacy.refresh();
      expect(legacy.pending, isNull);
      expect(store.values, isEmpty);
      c.dispose();
      reopened.dispose();
      legacy.dispose();
    },
  );

  test(
    'durable store accepts empty stock and location requests, rejects credentials',
    () async {
      final directory = await Directory.systemTemp.createTemp('workspace-ui-');
      try {
        final store = FileConsoleMutationRepository(
          File('${directory.path}/pending.json'),
        );
        for (final change in [
          {'resource_id': 'box', 'available_positions': <String>[]},
          {
            'labware_positions': {'plate': 'E3'},
          },
        ]) {
          final request = {
            'action': 'update',
            'request_id': 'identity',
            ...change,
          };
          await store.save('workspace-state', request);
          expect(
            await FileConsoleMutationRepository(
              store.file,
            ).read('workspace-state'),
            request,
          );
          await store.clear('workspace-state');
          await expectLater(
            store.save('workspace-state', {...request, 'token': 'forbidden'}),
            throwsFormatException,
          );
        }
      } finally {
        await directory.delete(recursive: true);
      }
    },
  );

  testWidgets(
    'existing box dialog selects another box and saves empty physical stock',
    (tester) async {
      final api = WorkspaceApi(),
          c = NativeSupplyInteractor(api, MemoryConsoleMutationRepository());
      await c.refresh();
      c.open('box-50');
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: NativeSupplyDialog(controller: c)),
        ),
      );
      expect(find.text('Physical workstation'), findsOneWidget);
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('box-300').last);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Empty box'));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(CheckboxListTile));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Save availability'));
      await tester.pumpAndSettle();
      expect(api.updates.single['resource_id'], 'box-300');
      expect(api.updates.single['available_positions'], isEmpty);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      c.dispose();
    },
  );

  testWidgets(
    'plate dialog saves the chosen physical location without any move command',
    (tester) async {
      final api = WorkspaceApi(),
          c = NativeWorkspaceStateInteractor(
            api,
            MemoryConsoleMutationRepository(),
          );
      await c.refresh();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: NativePositionDialog(state: c, labware: 'plate'),
          ),
        ),
      );
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('E3').last);
      await tester.pumpAndSettle();
      await tester.tap(find.byType(CheckboxListTile));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Save location'));
      await tester.pumpAndSettle();
      expect(api.updates.single['labware_positions'], {'plate': 'E3'});
      expect(find.text('plate · recorded location: E3'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      c.dispose();
    },
  );
}
