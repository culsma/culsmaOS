import '../model/console_model.dart';

/// Presentation only: folding a result never closes or changes its experiment.
class NativeWindowLifecycleInteractor {
  final observedFinishedRuns = <String>{};

  bool isFinishedResult(Map<String, dynamic>? run) =>
      {'completed', 'cancelled', 'rejected'}.contains(run?['status']);

  /// Detect once, so a user-restored result stays open on subsequent polls.
  bool observeFinishedRun(String runId, Map<String, dynamic> run) {
    if (!isFinishedResult(run)) return false;
    return observedFinishedRuns.add(runId);
  }

  void foldFinishedResults(
    List<ConsoleWindowModel> windows,
    Map<String, Map<String, dynamic>> runs, {
    required String? keepWindowId,
    required bool Function(String runId) canFoldRun,
  }) {
    for (final window in windows) {
      final runId = window.entityId;
      if (window.view == 'experiment' &&
          runId != null &&
          window.id != keepWindowId &&
          isFinishedResult(runs[runId]) &&
          canFoldRun(runId)) {
        window.minimized = true;
      }
    }
  }
}
