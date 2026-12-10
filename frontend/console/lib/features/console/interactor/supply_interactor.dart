import 'dart:convert';
import 'package:flutter/foundation.dart';
import '../../../api/console_api.dart';
import '../repository/mutation_repository.dart';
import 'workspace_state_interactor.dart';

class NativeSupplyInteractor extends ChangeNotifier {
  final NativeWorkspaceStateInteractor state;
  final selected = <String>{};
  String? resourceId, editingRevision;
  bool editing = false, acknowledged = false, disposed = false;
  NativeSupplyInteractor(ConsoleApi api, ConsoleMutationRepository? repository)
    : state = NativeWorkspaceStateInteractor(api, repository) {
    state.addListener(observe);
  }
  Map<String, dynamic> get racks =>
      Map<String, dynamic>.from(state.data?['supplies'] ?? {});
  List<String> get resources => racks.keys.toList();
  Map<String, dynamic>? get data => state.data == null
      ? null
      : {...state.data!, ...?racks[resourceId], 'resource_id': resourceId};
  Map<String, dynamic>? get pending => state.pending;
  String? get error => state.error;
  String? get message => state.message;
  bool get busy => state.busy;
  bool get blocked => state.blocked;
  bool get refreshing => state.refreshCompletion != null;
  bool get supported =>
      state.data?['stock_editable'] == true && resources.isNotEmpty;
  List<String> get positions =>
      List<String>.from(data?['position_choices'] ?? []);
  // Compare facts relevant to this box, not a whole-configuration hash.
  String get revision => jsonEncode([
    state.data?['device_id'],
    state.data?['mode'],
    resourceId,
    data?['position_choices'],
    data?['current_load']?['request_id'],
    data?['used_count'],
  ]);
  bool get stale => editingRevision != revision;
  bool get canApply =>
      supported &&
      state.editable &&
      acknowledged &&
      !stale &&
      resources.contains(resourceId);
  void emit() {
    if (!disposed) notifyListeners();
  }

  void observe() {
    if (!editing && !resources.contains(resourceId))
      resourceId = resources.firstOrNull;
    if (editing && message != null && pending == null && error == null) {
      editing = false;
      acknowledged = false;
    }
    emit();
  }

  Future<void> restore() => state.restore();
  Future<void> refresh() => state.refresh();
  void open([String? resource]) {
    if (busy) return;
    state.message = null;
    editing = true;
    selectResource(resource ?? resourceId ?? resources.firstOrNull);
  }

  void selectResource(String? value) {
    if (busy || pending != null || !resources.contains(value)) return;
    resourceId = value;
    editingRevision = revision;
    selected
      ..clear()
      ..addAll(positions);
    acknowledged = false;
    emit();
  }

  void close() {
    if (!busy) {
      editing = false;
      acknowledged = false;
      emit();
    }
  }

  void choose(String position, bool value) {
    if (busy || pending != null || !positions.contains(position)) return;
    if (value) {
      selected.add(position);
    } else {
      selected.remove(position);
    }
    acknowledged = false;
    emit();
  }

  void selectAll(bool value) {
    if (busy || pending != null) return;
    selected
      ..clear()
      ..addAll(value ? positions : <String>[]);
    acknowledged = false;
    emit();
  }

  void acknowledge(bool value) {
    if (!busy && pending == null) {
      acknowledged = value;
      emit();
    }
  }

  Future<void> apply() async {
    if (state.refreshCompletion != null) await state.refreshCompletion!.future;
    if (!canApply) return;
    await state.update({
      'resource_id': resourceId,
      'available_positions': positions.where(selected.contains).toList(),
    });
  }

  Future<void> check([String? id]) => state.check();
  @override
  void dispose() {
    disposed = true;
    state.removeListener(observe);
    state.dispose();
    super.dispose();
  }
}
