import 'dart:ui';

enum SupplyKind { pipetteTip, counterbalanceWater }

enum StockBasis { recorded, declared, upperBound, unknown }

/// A read-only preflight row, never a measurement or a stock update.
class SupplyEstimate {
  final SupplyKind kind;
  final StockBasis basis;
  final String resourceId;
  final String? well;
  final num required;
  final num? initial, remaining;

  const SupplyEstimate._(
    this.kind,
    this.basis,
    this.resourceId,
    this.well,
    this.initial,
    this.required,
    this.remaining,
  );

  static SupplyEstimate? fromRecord(Object? row) {
    if (row is! Map) return null;
    final kind = switch ((row['kind'], row['unit'])) {
      ('pipette_tip', 'piece') => SupplyKind.pipetteTip,
      ('counterbalance_water', 'uL') => SupplyKind.counterbalanceWater,
      _ => null,
    };
    final basis = switch (row['basis']) {
      'recorded' => StockBasis.recorded,
      'declared' => StockBasis.declared,
      'upper_bound' => StockBasis.upperBound,
      'unknown' => StockBasis.unknown,
      _ => null,
    };
    final id = row['resource_id'], well = row['well'];
    final initial = row['initial'],
        needed = row['required'],
        left = row['remaining'];
    if (kind == null || basis == null || id is! String || id.trim().isEmpty)
      return null;
    if (kind == SupplyKind.pipetteTip
        ? well != null
        : well is! String || well.trim().isEmpty)
      return null;
    bool valid(Object? n) =>
        n is num &&
        n.isFinite &&
        n >= 0 &&
        (kind != SupplyKind.pipetteTip || n is int);
    if (!valid(needed)) return null;
    if (basis == StockBasis.unknown
        ? initial != null || left != null
        : !valid(initial) || !valid(left)) {
      return null;
    }
    return SupplyEstimate._(kind, basis, id, well, initial, needed, left);
  }
}

class ConsoleWindowModel {
  final String id, view, title;
  final String? entityId;
  Rect bounds;
  bool minimized = false, maximized = false;
  ConsoleWindowModel(
    this.id,
    this.view,
    this.title,
    this.entityId,
    this.bounds,
  );
}

class ConsoleWindowDescriptor {
  final String view, label;
  const ConsoleWindowDescriptor(this.view, this.label);
  static const applications = [
    ConsoleWindowDescriptor('files', 'Files'),
    ConsoleWindowDescriptor('workstation', 'Workstation'),
    ConsoleWindowDescriptor('settings', 'System Settings'),
    ConsoleWindowDescriptor('system_info', 'System Info'),
    ConsoleWindowDescriptor('developer', 'Developer'),
  ];
}

/// Validated presentation geometry supplied by the owning driver through the OS.
class RecordedDeck {
  final String label;
  final List<Map<String, dynamic>> positions, carriers;
  RecordedDeck(this.label, this.positions, this.carriers);

  /// Presentation labels follow carrier order, independently of physical rails.
  static String carrierLabel(int index) {
    if (index < 0) throw RangeError.value(index, 'index');
    var value = index + 1, label = '';
    while (value > 0) {
      value--;
      label = String.fromCharCode(65 + value % 26) + label;
      value ~/= 26;
    }
    return label;
  }

  static RecordedDeck? fromLayout(Map<String, dynamic>? envelope) {
    if (envelope?['status'] != 'available') return null;
    final definition = envelope?['layout']?['definition'];
    final scene = definition?['diagram']?['scene'];
    if (scene is! Map ||
        scene['positions'] is! List ||
        scene['carriers'] is! List)
      return null;
    final positions = List<Map<String, dynamic>>.from(scene['positions']);
    final carriers = List<Map<String, dynamic>>.from(scene['carriers']);
    if (positions.isEmpty || positions.length > 128 || carriers.length > 128)
      return null;
    for (final c in carriers) {
      if (c['start'] is! int ||
          c['span'] is! int ||
          c['start'] < 0 ||
          c['span'] < 1 ||
          c['start'] + c['span'] > positions.length ||
          c['sites'] is! List ||
          c['sites'].isEmpty ||
          c['sites'].length > 16 ||
          c['placements'] is! List)
        return null;
    }
    return RecordedDeck(
      scene['label']?.toString() ?? 'Configured deck',
      positions,
      carriers,
    );
  }
}
