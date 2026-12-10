import 'package:flutter/material.dart';
import '../interactor/console_interactor.dart';
import '../interactor/supply_interactor.dart';

Future<void> showTipReplacement(
  BuildContext context,
  NativeConsoleInteractor console, {
  String? resourceId,
}) async {
  final c = console.supplies;
  if (c.editing ||
      console.layout.dirty ||
      console.layout.busy ||
      console.layout.writeUncertain ||
      console.layout.pendingRequest != null ||
      console.labware.pending != null)
    return;
  await c.refresh();
  if (!context.mounted) return;
  c.open(resourceId);
  await showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (_) => NativeSupplyDialog(controller: c),
  );
  c.close();
  await console.refresh();
}

class NativeSupplyPanel extends StatelessWidget {
  final NativeConsoleInteractor console;
  const NativeSupplyPanel({super.key, required this.console});
  @override
  Widget build(BuildContext context) {
    final c = console.supplies;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final resource in c.resources)
          ListTile(
            title: Text(resource),
            subtitle: Text(
              '${c.racks[resource]['available_count'] ?? 'Unknown'} available from records',
            ),
            trailing: OutlinedButton(
              onPressed: c.busy
                  ? null
                  : () => showTipReplacement(
                      context,
                      console,
                      resourceId: resource,
                    ),
              child: const Text('Update tips…'),
            ),
          ),
        if (c.error != null) Text(c.error!),
      ],
    );
  }
}

class NativeSupplyDialog extends StatelessWidget {
  final NativeSupplyInteractor controller;
  const NativeSupplyDialog({super.key, required this.controller});
  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: controller,
    builder: (context, _) {
      final c = controller;
      if (!c.editing) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (context.mounted && Navigator.of(context).canPop())
            Navigator.of(context).pop();
        });
      }
      final enabled = !c.busy && c.pending == null;
      return AlertDialog(
        title: const Text('Update tip availability'),
        content: SizedBox(
          width: 540,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  c.data?['mode'] == 'physical'
                      ? 'Physical workstation'
                      : 'Simulation workstation',
                ),
                const Text(
                  'Record the fresh tips currently available in this box. Previous usage remains in history.',
                ),
                if (c.busy) const LinearProgressIndicator(),
                if (c.error != null)
                  Text(
                    c.error!,
                    style: const TextStyle(color: Color(0xff924e25)),
                  ),
                if (!c.supported)
                  const Text(
                    'No editable tip sources are configured for this station.',
                  ),
                if (c.state.data?['editable'] == false)
                  const Text(
                    'Finish or review the current run before changing station state.',
                  ),
                if (c.resources.isNotEmpty)
                  DropdownButtonFormField<String>(
                    key: ValueKey('tip-source-${c.resourceId}'),
                    initialValue: c.resourceId,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'Tip box'),
                    items: c.resources
                        .map((r) => DropdownMenuItem(value: r, child: Text(r)))
                        .toList(),
                    onChanged: enabled ? c.selectResource : null,
                  ),
                Text(
                  '${c.data?['available_count'] ?? 'Unknown'} available from records',
                ),
                if (c.pending != null) ...[
                  const Text(
                    'A previous update is awaiting a receipt. Check it before making another change.',
                  ),
                  TextButton(
                    onPressed: c.busy ? null : c.check,
                    child: const Text('Check update status'),
                  ),
                  if (c.state.pendingSlot == 'workspace-state')
                    TextButton(
                      onPressed: c.busy ? null : c.state.retry,
                      child: const Text('Retry saved update'),
                    ),
                ] else if (c.supported) ...[
                  Wrap(
                    spacing: 8,
                    children: [
                      TextButton(
                        onPressed: enabled ? () => c.selectAll(true) : null,
                        child: const Text('Full box'),
                      ),
                      TextButton(
                        onPressed: enabled ? () => c.selectAll(false) : null,
                        child: const Text('Empty box'),
                      ),
                    ],
                  ),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: c.positions
                        .map(
                          (p) => FilterChip(
                            label: Text(p),
                            selected: c.selected.contains(p),
                            onSelected: enabled ? (v) => c.choose(p, v) : null,
                          ),
                        )
                        .toList(),
                  ),
                  Text('${c.selected.length} available positions selected'),
                  CheckboxListTile(
                    contentPadding: EdgeInsets.zero,
                    controlAffinity: ListTileControlAffinity.leading,
                    value: c.acknowledged,
                    onChanged: enabled
                        ? (v) => c.acknowledge(v ?? false)
                        : null,
                    title: Text(
                      c.data?['mode'] == 'physical'
                          ? 'I have checked this box; these are its available fresh tips'
                          : 'Use these available tips in the simulation',
                    ),
                  ),
                  if (c.stale)
                    const Text(
                      'This box changed. Close and reopen before saving.',
                    ),
                ],
                if ((c.data?['history'] as List? ?? []).isNotEmpty)
                  ExpansionTile(
                    title: const Text('Tip-box loading history'),
                    children: [
                      for (final row in c.data!['history'])
                        ListTile(
                          title: Text(
                            '${row['status']} · ${(row['positions'] as List).length} declared positions',
                          ),
                          subtitle: Text(
                            '${row['recorded_at'] ?? row['request_id']}',
                          ),
                        ),
                    ],
                  ),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: c.busy ? null : c.close,
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: c.canApply ? c.apply : null,
            child: Text(c.busy ? 'Saving…' : 'Save availability'),
          ),
        ],
      );
    },
  );
}
