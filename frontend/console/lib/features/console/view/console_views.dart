import 'package:flutter/material.dart';
import '../../layout/model/layout_model.dart';
import '../../layout/view/floor_plan_board.dart';
import '../../layout/view/layout_page.dart';
import 'settings_view.dart';
import '../interactor/console_interactor.dart';
import '../model/console_model.dart';
import 'labware_dialog.dart';
import 'supply_panel.dart';
import 'position_dialog.dart';
import 'recorded_deck.dart';
import 'system_information_view.dart';
import 'file_browser_view.dart';
import 'run_outcome_view.dart';
import 'run_review_view.dart';
import 'developer_view.dart';
import 'protocol_editor_view.dart';

class ConsoleViews extends StatelessWidget {
  final NativeConsoleInteractor console;
  final ConsoleWindowModel window;
  const ConsoleViews({super.key, required this.console, required this.window});
  @override
  Widget build(BuildContext context) => switch (window.view) {
    'files' => files(context),
    'editor' => NativeProtocolEditorView(
      key: ValueKey(window.entityId),
      console: console,
      path: window.entityId!,
    ),
    'workstation' => WorkstationRecords(console: console),
    'settings' => NativeSettingsView(console: console),
    'system_info' => NativeSystemInformationView(console: console),
    'developer' => NativeDeveloperView(controller: console.developer),
    'experiment' => experiment(),
    'preparation' => NativeRunReviewView(console: console),
    _ => const Center(child: Text('Unsupported view')),
  };
  Widget files(BuildContext context) => NativeFileBrowserView(console: console);

  Widget experiment() {
    final run = console.runs[window.entityId];
    if (run == null)
      return const Center(child: Text('Reading the experiment record…'));
    return NativeRunOutcomeView(console: console, run: run);
  }
}

class WorkstationRecords extends StatefulWidget {
  final NativeConsoleInteractor console;
  const WorkstationRecords({super.key, required this.console});
  @override
  State<WorkstationRecords> createState() => WorkstationRecordsState();
}

class WorkstationRecordsState extends State<WorkstationRecords> {
  final keys = <String, GlobalKey>{};
  String floorLevel = 'deck';
  @override
  void initState() {
    super.initState();
    widget.console.revealTarget = reveal;
  }

  Future<void> edit(BuildContext context, Map<String, dynamic> desired) =>
      showLabwareEditor(context, widget.console, desired);

  bool equipmentOpen = false;
  Future<bool> reveal(String id) async {
    if (keys[id]?.currentContext == null && mounted) {
      setState(() => equipmentOpen = true);
      await WidgetsBinding.instance.endOfFrame;
    }
    String? slot;
    final envelope = widget.console.station?['layout'];
    if (envelope?['layout']?['definition']?['schema'] == 'culsma_layout_v1') {
      final raw = envelope['layout'];
      try {
        slot =
            LayoutDefinition(
              Map<String, dynamic>.from(raw['definition']),
              Map<String, dynamic>.from(raw['configuration']),
            ).presentationPosition(
              Map<String, dynamic>.from(raw['configuration']),
              id,
            );
      } catch (_) {
        return false;
      }
    }
    final context = keys[id]?.currentContext ?? keys[slot]?.currentContext;
    if (context == null) return false;
    await Scrollable.ensureVisible(
      context,
      alignment: .5,
      duration: const Duration(milliseconds: 150),
    );
    return mounted;
  }

  Future<void> inspectSlot(
    BuildContext context,
    LayoutDefinition definition,
    Map<String, dynamic> configuration,
    String id,
  ) async {
    final all = definition.items(configuration),
        root = definition.occupant(configuration, id);
    final values = all
        .where(
          (item) =>
              definition.footprint(item).contains(id) ||
              (root != null && item.parent == root.name),
        )
        .toList();
    if (values.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'This declared position is empty. Use System Settings for supported layout changes.',
          ),
        ),
      );
      return;
    }
    LayoutItem? selected;
    if (values.length == 1)
      selected = values.single;
    else
      selected = await showDialog<LayoutItem>(
        context: context,
        builder: (context) => SimpleDialog(
          title: Text('Configured items · position $id'),
          children: [
            for (final item in values)
              SimpleDialogOption(
                onPressed: () => Navigator.pop(context, item),
                child: Text('${item.name} · ${item.model}'),
              ),
          ],
        ),
      );
    if (selected != null && context.mounted)
      await edit(context, {'item': selected.name, 'model': selected.model});
  }

  Widget outsideEquipment(
    BuildContext context,
    Map<String, dynamic>? envelope,
  ) {
    final definition = envelope?['layout']?['definition'],
        groups = definition?['diagram']?['groups'] as List? ?? [];
    if (groups.isEmpty) return const SizedBox.shrink();
    final objects = {
      for (final item in definition?['objects'] as List? ?? [])
        item['id']: item,
    };
    return ExpansionTile(
      key: ValueKey('outside-equipment-$equipmentOpen'),
      initiallyExpanded: equipmentOpen,
      onExpansionChanged: (value) => equipmentOpen = value,
      title: const Text(
        'Fixed equipment and placements outside the track deck',
      ),
      children: [
        for (final group in groups) ...[
          ListTile(title: Text(group['label'] ?? 'Configured equipment')),
          for (final id in group['objects'] as List? ?? [])
            if (objects[id] != null)
              ListTile(
                key: keys.putIfAbsent(id, () => GlobalKey()),
                title: Text(id),
                subtitle: Text(
                  objects[id]['model'] ?? 'Declared layout object',
                ),
                selected: widget.console.selectedEntity == id,
                onTap: () =>
                    edit(context, {'item': id, 'model': objects[id]['model']}),
              ),
        ],
      ],
    );
  }

  @override
  void dispose() {
    widget.console.revealTarget = null;
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = widget.console,
        envelope = c.station?['layout'] as Map<String, dynamic>?,
        deck = RecordedDeck.fromLayout(envelope);
    final floorPlan = envelope?['floor_plan'] as Map<String, dynamic>?;
    Widget board = const Text(
      'The driver does not provide a supported layout projection.',
    );
    if (deck != null)
      board = RecordedDeckBoard(
        deck: deck,
        keys: keys,
        selectedEntity: c.selectedEntity,
        onItem: (item) =>
            edit(context, {'item': item['id'], 'model': item['model']}),
        onSite: (parent, site) =>
            edit(context, {'parent': parent, 'site': site}),
      );
    else if (envelope?['layout']?['definition']?['schema'] ==
        'culsma_layout_v1') {
      try {
        final raw = envelope!['layout'],
            definition = LayoutDefinition(
              Map<String, dynamic>.from(raw['definition']),
              Map<String, dynamic>.from(raw['configuration']),
            );
        board = DeckBoard(
          definition: definition,
          positionKeys: keys,
          configuration: raw['configuration'],
          selected: null,
          enabled: true,
          onSelect: (id) => inspectSlot(
            context,
            definition,
            Map<String, dynamic>.from(raw['configuration']),
            id,
          ),
        );
      } catch (_) {
        board = const Text('Layout projection is unavailable.');
      }
    }
    return ListView(
      padding: const EdgeInsets.all(24),
      children: [
        const Text(
          'Workstation',
          style: TextStyle(fontSize: 24, fontWeight: FontWeight.w600),
        ),
        const SizedBox(height: 8),
        Text(
          'Station: ${c.station?['host']?['status'] ?? 'Reading…'} · declared geometry',
        ),
        const SizedBox(height: 20),

        if (floorPlan != null && (floorPlan['areas'] as List).isNotEmpty) ...[
          Text(
            'Station overview',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          if (floorPlan['configuration_current'] == false)
            const Text(
              'Station configuration changed. Check this layout in System Settings.',
            ),
          if ((floorPlan['areas'] as List).any(
            (area) => (area['level'] ?? 'deck') != 'deck',
          ))
            DropdownButton<String>(
              value: floorLevel,
              items: [
                for (final entry in floorLevels.entries)
                  DropdownMenuItem(value: entry.key, child: Text(entry.value)),
              ],
              onChanged: (level) => setState(() => floorLevel = level!),
            ),
          FutureBuilder<List<Map<String, dynamic>>>(
            future: c.readInstruments(envelope?['configuration_fingerprint']),
            builder: (context, snapshot) => FloorPlanBoard(
              plan: floorPlan,
              deck: FloorPlanDeck.fromLayout(envelope),
              level: floorLevel,
              instruments: snapshot.connectionState == ConnectionState.done
                  ? snapshot.data ?? const []
                  : const [],
            ),
          ),
          Wrap(
            spacing: 8,
            runSpacing: 6,
            children: [
              for (final item in (floorPlan['equipment'] as List).where(
                (item) => (floorPlan['areas'] as List).any(
                  (area) =>
                      area['id'] == item['area_id'] &&
                      (area['level'] ?? 'deck') == floorLevel,
                ),
              ))
                Tooltip(
                  message: item['handoff'] == null
                      ? 'Station placement'
                      : "${item['handoff']} · route unverified",
                  child: Chip(
                    avatar: Icon(floorPlanIcon(item['kind']), size: 16),
                    label: Text(item['name']),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 16),
        ],
        board,
        outsideEquipment(context, envelope),
        const SizedBox(height: 16),
        const Text(
          'Click a position to place, replace or remove its contents. No physical loading is inferred.',
        ),
        NativeSupplyPanel(console: c),
        for (final name in c.supplies.state.data?['movable_labware'] ?? [])
          ListTile(
            title: Text(name),
            subtitle: Text(
              'Recorded location: ${c.supplies.state.data?['positions']?[name] ?? 'Unknown'}',
            ),
            trailing: OutlinedButton(
              onPressed: c.working
                  ? null
                  : () => showPositionUpdate(context, c, name),
              child: const Text('Update plate location…'),
            ),
          ),
        if (c.supplies.pending != null)
          TextButton(
            onPressed: c.supplies.busy ? null : c.supplies.check,
            child: const Text('Check pending state update'),
          ),
        if (c.supplies.message != null) Text(c.supplies.message!),
        if (c.labware.message != null) Text(c.labware.message!),
        if (c.labware.error != null && !c.labware.editing)
          Text(c.labware.error!),
        if (c.labware.pending != null)
          TextButton(
            onPressed: c.labware.busy ? null : c.labware.checkStatus,
            child: const Text('Check pending layout save'),
          ),
        const SizedBox(height: 24),
        const Text(
          'Runs and history',
          style: TextStyle(fontSize: 18, fontWeight: FontWeight.w600),
        ),
        for (final run in c.station?['runs'] as List? ?? [])
          ListTile(
            title: Text(run['run_id']),
            subtitle: Text(run['status']),
            onTap: () {
              c.open('experiment', run['run_id']);
              c.refresh();
            },
          ),
      ],
    );
  }
}
