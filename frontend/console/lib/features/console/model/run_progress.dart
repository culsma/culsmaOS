/// Presentation of observed run state; batch duration is never estimated.
class NativeRunProgress {
  final String title, message;
  final bool busy;
  final double? fraction;
  final int? completed, sourceLine;
  final String? statement, scope, status;
  const NativeRunProgress(
    this.title,
    this.message, {
    this.busy = true,
    this.fraction,
    this.completed,
    this.sourceLine,
    this.statement,
    this.scope,
    this.status,
  });

  static NativeRunProgress? fromRun(Map run) {
    final observation = run['run_progress'];
    if (observation is Map) {
      final rawFraction = observation['fraction'];
      final fraction =
          rawFraction is num && rawFraction >= 0 && rawFraction <= 1
          ? rawFraction.toDouble()
          : null;
      return NativeRunProgress(
        '${observation['step_label'] ?? observation['title']}',
        '${observation['message'] ?? ''}',
        busy: observation['busy'] == true,
        fraction: fraction,
        completed: observation['completed_count'] as int?,
        statement: observation['statement'] as String?,
        sourceLine: observation['statement_line'] as int?,
        scope: observation['scope'] as String?,
        status:
            observation['status_label'] as String? ??
            (observation['busy'] == true
                ? 'Running'
                : '${observation['title']}'),
      );
    }

    final status = run['status'];
    if (!const {
      'ready',
      'queued',
      'running',
      'waiting',
      'preparing',
    }.contains(status))
      return null;
    final attempts = run['execution_evidence']?['attempts'] as List? ?? [];
    final outstanding = attempts.any(
      (a) =>
          a['evidence'] == null ||
          !const {'completed', 'rejected'}.contains(a['evidence']?['outcome']),
    );
    if (outstanding)
      return const NativeRunProgress(
        'Waiting for execution to finish',
        'The run is in progress. Completion will appear here automatically. This operation may return its result only when the whole method finishes.',
      );
    if (status == 'ready' || status == 'queued' || status == 'preparing')
      return const NativeRunProgress(
        'Preparing the experiment…',
        'Checking the loading plan and preparing execution. Results will appear here automatically.',
      );
    return const NativeRunProgress(
      'Experiment in progress…',
      'Waiting for the next execution update. Results will appear here automatically.',
    );
  }
}
