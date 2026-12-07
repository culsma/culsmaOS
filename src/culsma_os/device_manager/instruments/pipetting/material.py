"""Read source composition without interpreting vendor liquid classes or mutating state."""


def source_material_types(state, container):
    """Use the selected fraction's live constituents, not its parent well or label."""
    registry = state.get('content_registry', {})
    entries = container.get('component_entries')
    if entries is not None:
        refs = {entry['content_ref'] for entry in entries
                if entry.get('amount') != 0 or (entry.get('quantity') or {}).get('status') == 'unknown'}
    else:
        refs = {ref for ref, amount in container.get('components', {}).items() if amount != 0}
        refs.update(ref for ref, quantity in container.get('component_quantities', {}).items()
                    if quantity.get('status') == 'unknown' or quantity.get('value') != 0)
    return tuple(sorted({registry[ref]['content_type'] for ref in refs
                         if registry.get(ref, {}).get('content_type')}))
