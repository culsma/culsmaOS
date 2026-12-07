"""Immutable installed component sets, atomic next-start selection and rollback."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile
from .bootstrap import selected_packages, package_paths, update_storage_path
from .packages import inspect_wheel, validate_dependencies


def canonical_json(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()


class SoftwareUpdates:
    def __init__(self, root):
        self.root = update_storage_path(root)

    @contextmanager
    def write_lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / 'write.lock'
        from culsma_os.platform_support import ProcessFileLock
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        try:
            try:
                ProcessFileLock.acquire(fd)
                acquired = True
            except BlockingIOError:
                raise ValueError('UPDATE_WRITE_IN_PROGRESS') from None
            yield
        finally:
            if acquired:
                ProcessFileLock.release(fd)
            os.close(fd)

    def status(self):
        selected = selected_packages(self.root)
        running = os.environ.get('CULSMA_OS_RUNNING_GENERATION') or None
        from importlib import metadata
        from .packages import OWNERS
        installed = {}
        for name in OWNERS:
            try:
                dist = metadata.distribution(name)
            except metadata.PackageNotFoundError:
                continue
            installed[name] = {'version': dist.version, 'path': str(dist.locate_file(''))}
        return {**selected, 'running_generation': running, 'running_packages': installed,
                'process_id': os.getpid(), 'running_scope': 'calling_process',
                'restart_required': selected['generation'] != running,
                'activation': 'next_application_start'}

    def read_bundle(self, manifest):
        manifest = Path(manifest).resolve()
        value = json.loads(manifest.read_text(encoding='utf-8'))
        if set(value) != {'schema', 'packages'} or value['schema'] != 'culsma_software_update_v1' or not value['packages']:
            raise ValueError('UPDATE_MANIFEST_INVALID')
        packages = []
        for entry in value['packages']:
            if set(entry) != {'file', 'sha256'}:
                raise ValueError('UPDATE_MANIFEST_INVALID')
            path = manifest.parent / entry['file']
            if path.is_symlink() or path.parent != manifest.parent or path.name != entry['file']:
                raise ValueError('UPDATE_WHEEL_PATH_INVALID')
            packages.append((path, inspect_wheel(path, entry['sha256'])))
        if len({p['name'] for _, p in packages}) != len(packages):
            raise ValueError('UPDATE_DUPLICATE_COMPONENT')
        return packages

    def stage(self, manifest, expected_generation):
        candidates = self.read_bundle(manifest)
        with self.write_lock():
            current = selected_packages(self.root)
            if current['generation'] != expected_generation:
                raise ValueError('UPDATE_SELECTION_CHANGED')
            combined = {**current['packages'], **{p['name']: {k: v for k, v in p.items() if k != 'inventory'} | {'inventory_sha256': sha256(canonical_json(p['inventory'])).hexdigest()} for _, p in candidates}}
            validate_dependencies(combined)
            for path, package in candidates:
                target = self.root / 'packages' / package['sha256']
                if target.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=target.parent))
                try:
                    # Re-read verification inside the transaction before extracting.
                    private_wheel = staging / path.name
                    shutil.copyfile(path, private_wheel)
                    verified = inspect_wheel(private_wheel, package['sha256'])
                    with zipfile.ZipFile(private_wheel) as archive:
                        archive.extractall(staging / 'site')
                    (staging / 'inventory.json').write_bytes(canonical_json(verified['inventory']))
                    private_wheel.unlink()
                    staging.rename(target)
                finally:
                    if staging.exists():
                        shutil.rmtree(staging)
            generation_record = {'packages': combined, 'previous': expected_generation}
            raw = canonical_json(generation_record)
            generation = sha256(raw).hexdigest()
            directory = self.root / 'generations' / generation
            directory.mkdir(parents=True, exist_ok=True)
            (directory / 'manifest.json').write_bytes(raw)
            return {'generation': generation, 'packages': combined, 'status': 'staged', 'selected': False}

    def select(self, generation, expected_generation):
        with self.write_lock():
            current = selected_packages(self.root)
            if current['generation'] != expected_generation:
                raise ValueError('UPDATE_SELECTION_CHANGED')
            if generation is not None:
                if len(generation) != 64 or any(c not in '0123456789abcdef' for c in generation):
                    raise ValueError('UPDATE_GENERATION_INVALID')
                raw = (self.root / 'generations' / generation / 'manifest.json').read_bytes()
                if sha256(raw).hexdigest() != generation:
                    raise ValueError('UPDATE_GENERATION_CHANGED')
                record = json.loads(raw)
                validate_dependencies(record['packages'])
                package_paths(self.root, record)
                pointer = self.root / 'selected.new'
                pointer.write_bytes(canonical_json({'generation': generation}))
                pointer.replace(self.root / 'selected.json')
            else:
                (self.root / 'selected.json').unlink(missing_ok=True)
            return self.status()

    def rollback(self, expected_generation):
        current = selected_packages(self.root)
        if current['generation'] != expected_generation:
            raise ValueError('UPDATE_SELECTION_CHANGED')
        if expected_generation is None:
            return self.status()
        raw = json.loads((self.root / 'generations' / expected_generation / 'manifest.json').read_bytes())
        return self.select(raw['previous'], expected_generation)
