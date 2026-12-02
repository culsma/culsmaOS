import 'package:flutter/material.dart';
import '../model/run_progress.dart';

class NativeRunProgressPanel extends StatelessWidget {
  final Map run;
  const NativeRunProgressPanel({super.key, required this.run});
  @override
  Widget build(BuildContext context) {
    final progress = NativeRunProgress.fromRun(run);
    if (progress == null) return const SizedBox.shrink();
    return Semantics(
      container: true,
      label: 'Experiment progress',
      child: Card(
        key: const Key('run-progress'),
        margin: const EdgeInsets.symmetric(vertical: 16),
        child: Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (progress.scope != null) ...[
                Wrap(
                  spacing: 16,
                  runSpacing: 4,
                  children: [
                    Text(
                      progress.scope!,
                      style: Theme.of(context).textTheme.labelMedium,
                    ),
                    Text(progress.status ?? ''),
                  ],
                ),
                const SizedBox(height: 16),
              ],
              Wrap(
                spacing: 20,
                runSpacing: 4,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(
                    progress.title,
                    style: Theme.of(context).textTheme.titleMedium,
                  ),
                  if (progress.completed != null)
                    Text('${progress.completed} completed'),
                ],
              ),
              const SizedBox(height: 12),
              if (progress.fraction != null || progress.busy)
                LinearProgressIndicator(
                  value: progress.fraction,
                  semanticsLabel: 'Completed steps',
                ),
              const SizedBox(height: 20),
              if (progress.statement != null) ...[
                Wrap(
                  spacing: 16,
                  children: [
                    const Text('Current statement'),
                    if (progress.sourceLine != null)
                      Text('Line ${progress.sourceLine}'),
                  ],
                ),
                const SizedBox(height: 8),
                Container(
                  width: double.infinity,
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: Theme.of(
                      context,
                    ).colorScheme.surfaceContainerHighest,
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: SelectableText(
                    progress.statement!,
                    style: const TextStyle(fontFamily: 'Code'),
                  ),
                ),
              ] else
                Text(progress.message),
              if (!progress.busy && progress.statement != null) ...[
                const SizedBox(height: 12),
                Text(progress.message),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
