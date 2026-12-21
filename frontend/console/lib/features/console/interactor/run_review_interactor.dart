import '../model/console_model.dart';

/// Presents the existing loading plan without inventing inventory or hardware facts.
class NativeRunReviewInteractor {
  bool simulationAvailable(Map? station, [Map? inspection]) {
    final options = inspection?['preparation']?['execution_options'];
    if (options is Map) return options['simulation'] == true;
    final devices = station?['devices']?['devices'] as List? ?? [];
    return devices.isNotEmpty &&
        devices.every((d) => d['mode'] == 'simulation');
  }

  String location(Map? placement) {
    final parts = <String>[];
    for (final field in const {
      'track': 'Track',
      'slot': 'Slot',
      'site': 'Position',
    }.entries) {
      final value = placement?[field.key];
      if (value != null && value.toString().isNotEmpty)
        parts.add('${field.value} $value');
    }
    if (parts.isEmpty && placement?['carrier'] != null)
      parts.add('Carrier ${placement!['carrier']}');
    return parts.isEmpty
        ? 'Location not supplied by the driver'
        : parts.join(' · ');
  }

  String volume(dynamic value) {
    if (value is! num) return 'Amount not specified';
    return '${value == value.roundToDouble() ? value.toInt() : value} µL';
  }

  String containerInstruction(Map vessel) {
    final name = vessel['name']?.toString() ?? '';
    final well = vessel['well']?.toString() ?? '?';
    final label = name.isEmpty || name.startsWith('__lw_')
        ? 'Well $well'
        : '$name · position $well';
    if (vessel['expected_total'] == true) {
      return '$label — verify ${volume(vessel['volume_uL'])} total';
    }
    return vessel['volume_uL'] == 0
        ? '$label — leave empty'
        : '$label — load ${volume(vessel['volume_uL'])}';
  }

  String loadingInstructions(Map item) => [
    '${item['number']} · ${item['title']}',
    item['carrier_address'],
    if (item['placement']?['track'] != null)
      'Physical track ${item['placement']['track']}',
    if (item['supply'] == true)
      '${item['required'] ?? 'See checklist for quantity'} required · ${item['model'] ?? ''}',
    if (item['fixture'] == true && item['instructions'] != null)
      item['instructions'].toString(),
    for (final vessel in item['containers'] as List? ?? [])
      containerInstruction(vessel),
  ].join('\n');

  List<SupplyEstimate> supplyEstimates(Map? check) {
    if (check?['status'] != 'passed' ||
        check?['projected_path_complete'] != true)
      return const [];
    final rows = check?['supply_estimates'];
    if (rows is! List) return const [];
    return rows
        .map(SupplyEstimate.fromRecord)
        .whereType<SupplyEstimate>()
        .toList();
  }

  String supplyLabel(SupplyEstimate item) => switch (item.kind) {
    SupplyKind.pipetteTip => 'Tips · ${item.resourceId}',
    SupplyKind.counterbalanceWater =>
      'Counterbalance water · ${item.resourceId} / ${item.well}',
  };

  String supplyAmount(SupplyEstimate item, num? value, {bool stock = false}) {
    if (value == null) return 'Unknown';
    final amount = item.kind == SupplyKind.pipetteTip
        ? value.toString()
        : volume(value);
    return stock && item.basis == StockBasis.upperBound ? '≤ $amount' : amount;
  }

  /// Driver labels describe models; semantic names describe what to load.
  List<Map<String, dynamic>> loadingItems(
    Map plan, {
    List<SupplyEstimate> estimates = const [],
  }) {
    final pickups = {
      for (final item in estimates)
        if (item.kind == SupplyKind.pipetteTip) item.resourceId: item.required,
    };
    final result = <Map<String, dynamic>>[];
    for (final item in plan['loadout'] as List? ?? []) {
      final vessels = item['containers'] as List? ?? [];
      final kind =
          item['display']?['kind'] ??
          ((plan['items'] as List? ?? []).any(
                (v) =>
                    v['address']?['labware'] == item['labware'] &&
                    v['kind'] == 'well',
              )
              ? 'plate'
              : 'container');
      final names = vessels
          .map((v) => v['name']?.toString() ?? '')
          .where((v) => v.isNotEmpty && !v.startsWith('__'))
          .toList();
      result.add({
        ...Map<String, dynamic>.from(item),
        'id': item['labware'],
        'kind': kind,
        'title': names.isNotEmpty
            ? names.join(', ')
            : kind == 'plate'
            ? 'Destination plate'
            : 'Liquid container',
        'model_label':
            item['display']?['label'] ?? 'Container model not described',
        'supply': false,
        'carrier_address': carrierAddress(plan, item['placement']),
        'number': 'P${result.length + 1}',
      });
    }
    for (final supply in plan['supplies'] as List? ?? []) {
      result.add({
        ...Map<String, dynamic>.from(supply),
        if (supply['kind'] == 'tips' && pickups.containsKey(supply['id']))
          'required': pickups[supply['id']],
        'kind': supply['display']?['kind'] ?? supply['kind'] ?? 'container',
        'title':
            supply['display']?['label'] ??
            (supply['kind'] == 'tips' ? 'Tip rack' : 'Supply'),
        'model_label':
            supply['display']?['label'] ?? 'Supply model not described',
        'supply': true,
        'placement': supply,
        'carrier_address': carrierAddress(plan, supply),
        'number': 'P${result.length + 1}',
      });
    }
    for (final fixture in plan['installed_fixtures'] as List? ?? []) {
      result.add({
        ...Map<String, dynamic>.from(fixture),
        'fixture': true,
        'title': fixture['label'],
        'model_label': fixture['model'],
        'carrier_address': carrierAddress(plan, fixture['placement']),
        'number': 'P${result.length + 1}',
      });
    }
    return result;
  }

  String carrierAddress(Map plan, Map? placement) {
    final scene = plan['layout']?['definition']?['diagram']?['scene'];
    final carriers = scene?['carriers'] as List? ?? [];
    final index = carriers.indexWhere((c) => c['id'] == placement?['carrier']);
    if (index < 0) return location(placement);
    final site = placement?['site'];
    return 'Carrier ${RecordedDeck.carrierLabel(index)}${site == null ? '' : ' · Site $site'}';
  }

  String tipInstruction(Map supply) {
    final required = supply['required'];
    final count = supply['positions'] is List
        ? (supply['positions'] as List).length
        : null;
    return '${supply['model'] ?? 'Tip rack'} · ${location(supply)}\n'
        '${count == null ? 'Tip positions not specified' : '$count configured tip positions'}. '
        '${required == null ? 'Required quantity and remaining stock are checked before execution.' : '$required tips required; remaining stock is checked before execution.'}';
  }
}
