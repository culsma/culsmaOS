import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:culsma_console/api/console_api.dart';
import 'package:culsma_console/features/layout/interactor/layout_controller.dart';
import 'package:culsma_console/features/console/interactor/console_interactor.dart';
import 'package:culsma_console/features/console/view/preparation_layout.dart';
import 'package:culsma_console/features/console/view/run_review_view.dart';

void main() {
  testWidgets(
    'review and setup share read-only estimates by rack and water source',
    (tester) async {
      final api = LocalConsoleApi(
        DesktopConnection(Uri.parse('http://127.0.0.1:1'), 'unused'),
      );
      final layout = LayoutController(api);
      final c = NativeConsoleInteractor(api, layout);
      c.inspection = jsonDecode(
        File(
          'test/console/fixtures/standard_dilution_review.json',
        ).readAsStringSync(),
      );
      c.launchReview = {'program_id': 'standard_dilution.culs'};
      final preparation = c.inspection!['preparation'];
      final plan = preparation['plan'];
      plan['installed_fixtures'] = [
        {
          'id': 'fixture-a',
          'kind': 'fixture',
          'label': 'Fixture',
          'model': 'Base',
          'instructions': 'Installed',
          'placement': {},
        },
      ];
      final check = <String, dynamic>{
        'status': 'passed',
        'projected_path_complete': true,
        'supply_estimates': [
          {
            'kind': 'pipette_tip',
            'resource_id': 'HTF_B4_TEST',
            'unit': 'piece',
            'basis': 'upper_bound',
            'well': null,
            'initial': 12,
            'required': 2,
            'remaining': 10,
          },
          {
            'kind': 'counterbalance_water',
            'resource_id': 'aux-water',
            'well': '1',
            'unit': 'uL',
            'basis': 'declared',
            'initial': 500,
            'required': 180,
            'remaining': 320,
          },
          {
            'kind': 'pipette_tip',
            'resource_id': 'rack-2',
            'unit': 'piece',
            'basis': 'unknown',
            'initial': null,
            'required': 1,
            'remaining': null,
          },
          {
            'kind': 'pipette_tip',
            'resource_id': 'HTF_B4_TEST',
            'unit': 'uL',
            'basis': 'recorded',
            'initial': 12,
            'required': 9,
            'remaining': 3,
          },
        ],
      };
      preparation['device_check'] = check;
      final estimates = c.review.supplyEstimates(check);
      expect(estimates, hasLength(3));
      expect(
        c.review.supplyEstimates({...check, 'projected_path_complete': false}),
        isEmpty,
      );
      expect(
        c.review.supplyEstimates({...check, 'status': 'rejected'}),
        isEmpty,
      );
      final rack = c.review
          .loadingItems(plan, estimates: estimates)
          .singleWhere((item) => item['id'] == 'HTF_B4_TEST');
      expect(rack['required'], 2);
      expect(c.review.loadingInstructions(rack), contains('2 required'));
      expect(plan['supplies'].single['required'], isNull);
      for (final view in [
        NativeRunReviewView(console: c),
        SingleChildScrollView(
          child: NativePreparationLayout(
            plan: {...plan, 'preflight': check},
            review: c.review,
          ),
        ),
      ]) {
        await tester.pumpWidget(MaterialApp(home: Scaffold(body: view)));
        expect(find.byKey(const Key('supply-estimates')), findsOneWidget);
        expect(find.text('≤ 10'), findsOneWidget);
        expect(find.text('Unknown'), findsNWidgets(2));
        expect(
          find.text('Counterbalance water · aux-water / 1'),
          findsOneWidget,
        );
        expect(find.text('180 µL'), findsOneWidget);
        expect(find.textContaining('2 tips required'), findsOneWidget);
        expect(find.textContaining('configured tip positions'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
      await tester.pumpWidget(const SizedBox());
      c.dispose();
      layout.dispose();
      api.close();
    },
  );

  testWidgets(
    'rejected device preparation retains the layout and explains the blocker',
    (tester) async {
      final api = LocalConsoleApi(
        DesktopConnection(Uri.parse('http://127.0.0.1:1'), 'unused'),
      );
      final layout = LayoutController(api);
      final c = NativeConsoleInteractor(api, layout);
      c.inspection = jsonDecode(
        File(
          'test/console/fixtures/standard_dilution_review.json',
        ).readAsStringSync(),
      );
      c.inspection!['preparation']['status'] = 'blocked';
      c.inspection!['preparation']['device_check'] = {
        'status': 'rejected',
        'issues': [
          {
            'summary': 'No configured device can perform this step.',
            'action': 'Configure a compatible module.',
            'span': 'protocol.culs:12',
          },
          {
            'summary':
                'aseptic — Only partially supported. Sterility is unverified.',
            'action':
                'Review the transfer constraints and choose a compatible method or device.',
            'device_id': 'preview-device',
            'execution_mode': 'simulation',
            'span': {'line': 17},
          },
        ],
        'diagnostics': [
          {
            'code': 'PREFLIGHT_OPERATION_REJECTED',
            'message': 'PROCESSING_MODULE_UNAVAILABLE',
          },
        ],
      };
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: NativeRunReviewView(console: c)),
        ),
      );
      expect(
        find.text('Cannot run with the current workstation configuration.'),
        findsOneWidget,
      );
      expect(
        find.text('No configured device can perform this step.'),
        findsOneWidget,
      );
      expect(
        find.textContaining('Configure a compatible module.'),
        findsOneWidget,
      );
      expect(
        find.textContaining(
          'aseptic — Only partially supported. Sterility is unverified.',
        ),
        findsOneWidget,
      );
      expect(
        find.textContaining('Protocol line 17\npreview-device · simulation'),
        findsOneWidget,
      );
      expect(find.text('Run simulation'), findsNothing);
      expect(find.text('Ready to confirm'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      c.dispose();
      layout.dispose();
      api.close();
    },
  );
  testWidgets(
    'background reads do not change a checked review or its geometry',
    (tester) async {
      // Real production presentation models; no network calls or mocked methods.
      final api = LocalConsoleApi(
        DesktopConnection(Uri.parse('http://127.0.0.1:1'), 'unused'),
      );
      final layout = LayoutController(api);
      final c = NativeConsoleInteractor(api, layout);
      c.selectedFile = 'standard_dilution.culs';
      c.station = {
        'devices': {
          'devices': [
            {'mode': 'simulation'},
          ],
        },
      };
      c.inspection = jsonDecode(
        File(
          'test/console/fixtures/standard_dilution_review.json',
        ).readAsStringSync(),
      );
      c.launchReview = {'program_id': 'standard_dilution.culs'};
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: AnimatedBuilder(
              animation: c,
              builder: (_, _) => NativeRunReviewView(console: c),
            ),
          ),
        ),
      );
      expect(find.text('Run simulation'), findsOneWidget);
      expect(
        tester
            .widget<FilledButton>(find.byKey(const Key('hardware-run')))
            .onPressed,
        isNull,
      );
      expect(find.text('Track 36 · Position 2'), findsOneWidget);
      expect(find.textContaining('__lw_plate'), findsNothing);
      final button = find.byKey(const Key('confirm-run'));
      final bounds = tester.getRect(button);
      for (final busy in [true, false, true, false]) {
        c.busy = busy;
        c.notifyViewChanged();
        await tester.pump();
        expect(find.text('Ready to confirm'), findsOneWidget);
        expect(find.byType(LinearProgressIndicator), findsNothing);
        expect(tester.getRect(button), bounds);
        expect(tester.widget<FilledButton>(button).onPressed, isNotNull);
      }
      c.checkingRun = true;
      c.notifyViewChanged();
      await tester.pump();
      expect(find.text('Checking the experiment…'), findsOneWidget);
      expect(tester.widget<FilledButton>(button).onPressed, isNull);
      c.checkingRun = false;
      c.submittingRun = true;
      c.notifyViewChanged();
      await tester.pump();
      expect(find.text('Starting the simulation…'), findsOneWidget);
      expect(tester.widget<FilledButton>(button).onPressed, isNull);
      await tester.pumpWidget(const SizedBox());
      c.dispose();
      layout.dispose();
      api.close();
    },
  );
}
