"""Stdlib-only startup loader, copied into the product before importing any OS/driver code."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys


def update_storage_path(root):
    """Use Windows extended paths for both package verification and later imports."""
    resolved = str(Path(root).resolve())
    if os.name == 'nt' and not resolved.startswith('\\\\?\\'):
        resolved = ('\\\\?\\UNC\\' + resolved[2:] if resolved.startswith('\\\\')
                    else '\\\\?\\' + resolved)
    return Path(resolved)


def selected_packages(root):
    root = update_storage_path(root)
    pointer = root / 'selected.json'
    if not pointer.exists():
        return {'generation': None, 'packages': {}}
    if pointer.is_symlink():
        raise ValueError('UPDATE_POINTER_IS_LINK')
    selected = json.loads(pointer.read_text(encoding='utf-8'))
    generation = selected['generation']
    if not isinstance(generation, str) or len(generation) != 64 or any(c not in '0123456789abcdef' for c in generation):
        raise ValueError('UPDATE_GENERATION_INVALID')
    directory = root / 'generations' / generation
    raw = (directory / 'manifest.json').read_bytes()
    if sha256(raw).hexdigest() != generation:
        raise ValueError('UPDATE_GENERATION_CHANGED')
    manifest = json.loads(raw)
    return {'generation': generation, 'packages': manifest['packages']}


def package_paths(root, selection=None):
    root = update_storage_path(root)
    paths = []
    selection = selected_packages(root) if selection is None else selection
    for record in selection['packages'].values():
        digest = record['sha256']
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('UPDATE_PACKAGE_HASH_INVALID')
        site = root / 'packages' / digest / 'site'
        if not site.is_dir() or site.is_symlink() or not site.resolve().is_relative_to(root):
            raise ValueError('UPDATE_PACKAGE_UNAVAILABLE')
        raw_inventory = (site.parent / 'inventory.json').read_bytes()
        if sha256(raw_inventory).hexdigest() != record['inventory_sha256']:
            raise ValueError('UPDATE_INSTALLED_INVENTORY_CHANGED')
        inventory = json.loads(raw_inventory)
        for name, expected in inventory.items():
            path = site / name
            if path.is_symlink() or not path.resolve().is_relative_to(site) or sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError('UPDATE_INSTALLED_FILE_CHANGED')
        actual = {str(p.relative_to(site)).replace('\\', '/') for p in site.rglob('*') if p.is_file() and p.suffix != '.pyc'}
        if actual != set(inventory):
            raise ValueError('UPDATE_INSTALLED_FILE_SET_CHANGED')
        paths.append(str(site))
    return paths


def activate_startup(root):
    """Activate only in a new interpreter; never reload a running driver."""
    selection = selected_packages(root)
    paths = package_paths(root, selection)
    sys.path[:0] = [p for p in paths if p not in sys.path]
    os.environ['CULSMA_OS_UPDATE_ROOT'] = str(Path(root).resolve())
    os.environ['CULSMA_OS_RUNNING_GENERATION'] = selection['generation'] or ''
    inherited = os.environ.get('PYTHONPATH', '').split(os.pathsep)
    os.environ['PYTHONPATH'] = os.pathsep.join(dict.fromkeys([*paths, *(p for p in inherited if p)]))
    return paths
