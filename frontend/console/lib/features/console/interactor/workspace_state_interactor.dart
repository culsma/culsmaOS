import 'dart:async';
import 'dart:math';
import 'package:flutter/foundation.dart';
import '../../../api/console_api.dart';
import '../repository/mutation_repository.dart';

/// One durable mutation owner for operator-declared stock and plate locations.
class NativeWorkspaceStateInteractor extends ChangeNotifier {
  static const endpoint = '/api/v1/workspace/state';
  final ConsoleApi api;
  final ConsoleMutationRepository? repository;
  Map<String, dynamic>? data, pending;
  String? error, message;
  String pendingSlot = 'workspace-state';
  bool readFailed = false;
  bool busy = false, blocked = false, disposed = false, positionEditing = false;
  Completer<void>? refreshCompletion;
  NativeWorkspaceStateInteractor(this.api, this.repository);
  bool get editable =>
      data?['editable'] == true &&
      !readFailed &&
      !busy &&
      !blocked &&
      pending == null &&
      repository != null;
  void emit() {
    if (!disposed) notifyListeners();
  }

  String requestId() => List.generate(
    16,
    (_) => Random.secure().nextInt(256).toRadixString(16).padLeft(2, '0'),
  ).join();

  Future<void> restore() async {
    try {
      pending = await repository?.read('workspace-state');
      final legacy = await repository?.read('supplies');
      if (legacy != null) {
        if (pending != null)
          throw const FormatException(
            'Multiple pending state updates need review.',
          );
        pending = legacy;
        pendingSlot = 'supplies';
      }
    } catch (e) {
      blocked = true;
      error = 'Saved state update cannot be read: $e';
    }
  }

  Future<void> refresh() async {
    if (busy) return;
    if (refreshCompletion != null) return refreshCompletion!.future;
    final completion = Completer<void>();
    refreshCompletion = completion;
    try {
      data = await api.command(endpoint, {'action': 'read'});
      readFailed = false;
      if (pending != null) await readStatus();
    } catch (e) {
      readFailed = true;
      error = 'Workstation state unavailable: $e';
    } finally {
      refreshCompletion = null;
      completion.complete();
      emit();
    }
  }

  Future<void> update(Map<String, dynamic> change) async {
    if (refreshCompletion != null) await refreshCompletion!.future;
    if (!editable) return;
    busy = true;
    error = null;
    message = null;
    emit();
    try {
      final request = {
        'action': 'update',
        'request_id': requestId(),
        ...change,
      };
      await repository!.save('workspace-state', request);
      pendingSlot = 'workspace-state';
      pending = request;
      await sendPending();
    } catch (e) {
      error = e.toString();
    } finally {
      busy = false;
      emit();
    }
    await refresh();
  }

  Future<void> sendPending() async {
    try {
      final receipt = await api.command(endpoint, pending!);
      await accept(receipt);
    } on ConsoleApiError catch (e) {
      // A transport failure may follow a committed update. Keep its identity.
      if (!e.responseUnknown && e.status != null && e.status! < 500) {
        await repository!.clear(pendingSlot);
        pending = null;
      }
      error = e.responseUnknown
          ? 'Save response unknown. Check status before continuing.'
          : e.code;
    }
  }

  Future<void> accept(Map<String, dynamic> receipt) async {
    if (pending == null || receipt['request_id'] != pending!['request_id'])
      return;
    if (receipt['status'] == 'applied' || receipt['status'] == 'rejected') {
      await repository!.clear(pendingSlot);
      pending = null;
      error = receipt['status'] == 'rejected'
          ? 'State update was rejected.'
          : null;
      message = receipt['status'] == 'applied'
          ? 'Workstation state saved. Previous history is retained.'
          : null;
    }
  }

  Future<void> readStatus() async {
    if (pending == null) return;
    final result = await api.command(
      pendingSlot == 'supplies' ? '/api/v1/consumables' : endpoint,
      {'action': 'status', 'request_id': pending!['request_id']},
    );
    await accept(result);
  }

  Future<void> check() async {
    if (refreshCompletion != null) await refreshCompletion!.future;
    if (busy || blocked) return;
    busy = true;
    try {
      await readStatus();
    } catch (e) {
      error = 'Update status unavailable: $e';
    } finally {
      busy = false;
    }
    await refresh();
  }

  /// Explicit retry keeps the original request identity; never replay a legacy hardware/model mutation.
  Future<void> retry() async {
    if (refreshCompletion != null) await refreshCompletion!.future;
    if (busy || blocked || pending == null || pendingSlot != 'workspace-state')
      return;
    busy = true;
    emit();
    try {
      await sendPending();
    } catch (e) {
      error = e.toString();
    } finally {
      busy = false;
    }
    await refresh();
  }

  @override
  void dispose() {
    disposed = true;
    super.dispose();
  }
}
