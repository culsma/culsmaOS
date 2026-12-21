"""Check wheel entry points and sdist inputs without importing unpublished dependencies."""
import argparse
import configparser
from email.parser import BytesParser
from hashlib import sha256
import json
import re
from pathlib import Path
import tarfile
import tomllib
import zipfile


class DistributionAudit:
    required_inputs = ('assets/culsma-logo.png', 'assets/culsma-os-wordmark.png', 'pyproject.toml', 'requirements/preview-constraints.txt',
                       'tools/distribution/manifest.json', 'tools/distribution/release.json',
                       'tools/check_release.py', 'requirements/release-downloads.txt',
                       'tools/desktop/dependencies-lock.json', 'tools/desktop/simulator-requirements.txt',
                       'tools/desktop/mcp-requirements.txt', 'frontend/console/pubspec.yaml',
                       'tests/acceptance/manifests/protocols.json',
                       'tests/acceptance/manifests/resident.json',
                       'tests/architecture/module-map.json', 'tests/conftest.py',
                       'tests/support/paths.py', 'tools/build_preview_dependencies.py',
                       'tests/support/console/visible_panel.mjs', 'tests/modules/console/goldens/loading-layout-1280.png',
                       'tools/windows/build.ps1', 'tools/windows/install.ps1', 'tools/driver_wheels.py', 'setup.cfg',
                       'frontend/console/windows/runner/main.cpp', 'frontend/console/windows/runner/resources/app_icon.ico',
                       'frontend/console/windows/flutter/generated_plugin_registrant.cc',
                       'frontend/console/windows/flutter/generated_plugins.cmake',
                       'examples/transfer/transfer.culs', 'examples/transfer/deck.json',
                       'tests/fixtures/driver_framework/opentrons/transfer.culs')

    def inspect(self, directory):
        wheels, sources = list(directory.glob('culsma_os-*.whl')), list(directory.glob('culsma_os-*.tar.gz'))
        if len(wheels) != 1 or len(sources) != 1:
            raise ValueError('DISTRIBUTION_ARTIFACTS_REQUIRED')
        wheel, source = wheels[0], sources[0]
        with zipfile.ZipFile(wheel) as archive:
            metadata_names = [n for n in archive.namelist() if n.endswith('.dist-info/METADATA')]
            if len(metadata_names) != 1:
                raise ValueError('DISTRIBUTION_METADATA_REQUIRED')
            metadata = BytesParser().parsebytes(archive.read(metadata_names[0]))
            entries = configparser.ConfigParser()
            entries.read_string(archive.read(metadata_names[0].rsplit('/', 1)[0] + '/entry_points.txt').decode())
            if dict(entries['console_scripts']) != {'culsma-os': 'culsma_os.cli:CulsmaOSCLI.main'}:
                raise ValueError('DISTRIBUTION_CONSOLE_OWNERSHIP_INVALID')
            if any(entries.has_option('culsma.program_executors', name)
                   for name in ('opentrons-simulator', 'os-opentrons-simulator')):
                raise ValueError('DISTRIBUTION_EXECUTOR_OWNERSHIP_INVALID')
            code = {n: archive.read(n) for n in archive.namelist() if n.startswith('culsma_os/')}
            console_assets = ('web/index.html', 'web/app.js', 'web/programs.js', 'web/interaction.js', 'web/setup.js', 'web/setup-layout.js', 'web/setup-deck.js', 'web/layout-import.js', 'web/style.css',
                              'web/assets/culsma-logo.png', 'web/assets/culsma-os-wordmark.png')
            if ('culsma_os/console/__init__.py' in code
                    and any('culsma_os/console/' + asset not in code for asset in console_assets)):
                raise ValueError('DISTRIBUTION_CONSOLE_ASSET_MISSING')
        with tarfile.open(source) as archive:
            members = archive.getnames()
            prefix = members[0].split('/')[0] + '/'
            if any(prefix + path not in members for path in self.required_inputs):
                raise ValueError('DISTRIBUTION_SOURCE_INPUT_MISSING')
            public_diagrams = {prefix + 'diagrams/readme-overview.puml',
                               prefix + 'diagrams/readme-overview.svg'}
            internal_paths = tuple(prefix + path for path in (
                'docs/module/', 'docs/evidence/', 'docs/archive/', 'docs/release/',
                'docs/contracts/', 'design/'))
            if any(n.startswith(internal_paths)
                   or (n.startswith(prefix + 'docs/') and re.search(r'20\d{6}', n[len(prefix):]))
                   or n.startswith(prefix + 'culsmaOS-design/')
                   or (n.startswith(prefix + 'diagrams/')
                       and n not in public_diagrams and not n.endswith('/'))
                   for n in members):
                raise ValueError('DISTRIBUTION_INTERNAL_DESIGN_INCLUDED')
            if any('/run-artifacts/' in n or '/.venv/' in n for n in members):
                raise ValueError('DISTRIBUTION_LOCAL_STATE_INCLUDED')
            runtime = {member.name.removeprefix(prefix + 'src/') for member in archive
                       if member.isfile() and member.name.startswith(prefix + 'src/culsma_os/')}
            if runtime != code.keys():
                raise ValueError(f'DISTRIBUTION_CODE_MISMATCH: {sorted(runtime ^ code.keys())}')
            for path, payload in code.items():
                member = archive.extractfile(prefix + 'src/' + path)
                if member is None or member.read() != payload:
                    raise ValueError('DISTRIBUTION_CODE_MISMATCH')
            project = tomllib.loads(archive.extractfile(prefix + 'pyproject.toml').read().decode())['project']
        dependencies = metadata.get_all('Requires-Dist') or []
        # Wheel metadata must match the current source package, not the historical preview pin.
        required = project['dependencies']
        base_dependencies = [value for value in dependencies if ';' not in value or 'extra' not in value.split(';', 1)[1]]
        if sorted(map(self.normalize_dependency, required)) != sorted(map(self.normalize_dependency, base_dependencies)):
            raise ValueError('DISTRIBUTION_DEPENDENCY_CONTRACT_INVALID')
        return {'status': 'passed', 'runtime_imported': False,
                'scope': 'Archive structure only; does not claim runtime compatibility',
                'runtime_files_identical': len(code), 'requires_dist': dependencies,
                'artifacts': [{'name': p.name, 'sha256': sha256(p.read_bytes()).hexdigest()} for p in (wheel, source)]}

    @staticmethod
    def normalize_dependency(value):
        """Ignore whitespace and specifier ordering emitted by wheel builders."""
        compact = value.replace(' ', '')
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)(.*)', compact)
        if match is None:
            raise ValueError('DISTRIBUTION_DEPENDENCY_CONTRACT_INVALID')
        name, constraints = match.groups()
        return re.sub(r'[-_.]+', '-', name).lower() + ','.join(sorted(constraints.split(',')))

    @classmethod
    def main(cls):
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--directory', type=Path, required=True)
        args = parser.parse_args()
        print(json.dumps(cls().inspect(args.directory), indent=2))


if __name__ == '__main__':
    DistributionAudit.main()
