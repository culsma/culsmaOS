import 'package:flutter/material.dart';
import '../interactor/console_interactor.dart';
import '../interactor/workspace_state_interactor.dart';

Future<void> showPositionUpdate(
  BuildContext context,
  NativeConsoleInteractor console,
  String labware,
) async {
  final state = console.supplies.state;
  if (state.positionEditing ||
      console.layout.dirty ||
      console.layout.busy ||
      console.layout.writeUncertain ||
      console.layout.pendingRequest != null ||
      console.labware.pending != null)
    return;
  await state.refresh();
  if (!context.mounted) return;
  state.positionEditing = true;
  state.message = null;
  state.emit();
  await showDialog<void>(
    context: context,
    barrierDismissible: false,
    builder: (_) => NativePositionDialog(state: state, labware: labware),
  );
  state.positionEditing = false;
  state.emit();
  await console.refresh();
}

class NativePositionDialog extends StatefulWidget {
  final NativeWorkspaceStateInteractor state;
  final String labware;
  const NativePositionDialog({
    super.key,
    required this.state,
    required this.labware,
  });
  @override
  State<NativePositionDialog> createState() => NativePositionDialogState();
}

class NativePositionDialogState extends State<NativePositionDialog> {
  String? destination;
  bool acknowledged = false;
  Object? originalMode, originalDevice, originalLocation;
  @override
  void initState() {
    super.initState();
    rememberContext();
  }

  void rememberContext() {
    originalMode = widget.state.data?['mode'];
    originalDevice = widget.state.data?['device_id'];
    originalLocation = widget.state.data?['positions']?[widget.labware];
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.state,
    builder: (context, _) {
      final c = widget.state, name = widget.labware;
      final current = c.data?['positions']?[name];
      final choices = List<String>.from(
        c.data?['position_choices']?[name] ?? [],
      );
      final valid = choices.contains(destination);
      final stale =
          originalMode != c.data?['mode'] ||
          originalDevice != c.data?['device_id'] ||
          originalLocation != current;
      return AlertDialog(
        title: const Text('Update plate location'),
        content: SizedBox(
          width: 480,
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('$name · recorded location: ${current ?? 'Unknown'}'),
                const Text(
                  'Record where you have placed the plate. Saving does not move the robot.',
                ),
                if (c.busy) const LinearProgressIndicator(),
                if (stale)
                  const Text(
                    'The recorded location or station changed. Close and reopen before saving.',
                  ),
                if (c.error != null) Text(c.error!),
                if (c.data?['editable'] == false)
                  const Text(
                    'Finish or review the current run before changing station state.',
                  ),
                DropdownButtonFormField<String>(
                  key: ValueKey('destination-$destination-$valid'),
                  initialValue: valid ? destination : null,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Current physical location',
                  ),
                  items: choices
                      .map((p) => DropdownMenuItem(value: p, child: Text(p)))
                      .toList(),
                  onChanged: c.editable && !stale
                      ? (value) => setState(() {
                          destination = value;
                          acknowledged = false;
                        })
                      : null,
                ),
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  value: acknowledged,
                  title: Text(
                    c.data?['mode'] == 'physical'
                        ? 'I have placed the plate at this location'
                        : 'Use this location in the simulation',
                  ),
                  onChanged: c.editable && !stale && valid
                      ? (v) => setState(() => acknowledged = v ?? false)
                      : null,
                ),
                if (c.pending != null) ...[
                  TextButton(
                    onPressed: c.busy ? null : c.check,
                    child: const Text('Check update status'),
                  ),
                  if (c.pendingSlot == 'workspace-state')
                    TextButton(
                      onPressed: c.busy ? null : c.retry,
                      child: const Text('Retry saved update'),
                    ),
                ],
                if (c.message != null) Text(c.message!),
              ],
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: c.busy ? null : () => Navigator.of(context).pop(),
            child: const Text('Close'),
          ),
          FilledButton(
            onPressed:
                c.editable &&
                    !stale &&
                    valid &&
                    destination != current &&
                    acknowledged
                ? () async {
                    await c.update({
                      'labware_positions': {name: destination},
                    });
                    if (mounted)
                      setState(() {
                        acknowledged = false;
                        if (c.message != null && c.pending == null)
                          rememberContext();
                      });
                  }
                : null,
            child: const Text('Save location'),
          ),
        ],
      );
    },
  );
}
