"""Verify the current product pins without importing the OS or either driver."""
import argparse
from email.parser import BytesParser
from hashlib import sha256
import json
from pathlib import Path
import re
import tomllib
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SIMULATOR = 'culsma-opentrons-simulator'
HAMILTON = 'culsma-driver-hamilton'


def require_equal(actual, expected, source):
    if actual != expected:
        raise ValueError(f'{source}: expected {expected!r}, found {actual!r}')


def wheel_name(name, version):
    return f"{name.replace('-', '_')}-{version}-py3-none-any.whl"


def check_wheel(directory, name, version, digest=None):
    """Reject extra versions of the same package and verify its embedded identity."""
    filename = wheel_name(name, version)
    candidates = sorted(p.name for p in directory.glob(name.replace('-', '_') + '-*.whl'))
    require_equal(candidates, [filename], name)
    path = directory / filename
    actual = sha256(path.read_bytes()).hexdigest()
    if digest is not None:
        require_equal(actual, digest, filename)
    with ZipFile(path) as archive:
        metadata, = [p for p in archive.namelist() if p.endswith('.dist-info/METADATA')]
        headers = BytesParser().parsebytes(archive.read(metadata), headersonly=True)
    require_equal((headers['Name'], headers['Version']), (name, version), filename)
    return {'file': filename, 'sha256': actual}


def check_release(root=ROOT):
    """Check all checked-in consumers against the current release and the Mac lock."""
    release = json.loads((root / 'tools/distribution/release.json').read_text())
    version, components = release['os_version'], release['components']
    require_equal(set(components), {'culsma', SIMULATOR, HAMILTON}, 'release components')
    for name, row in components.items():
        if not re.fullmatch('[0-9a-f]{40}', row['commit']) or not re.fullmatch('[0-9a-f]{64}', row['sha256']):
            raise ValueError(f'{name}: invalid commit or wheel hash')
    pins = {name: f"{name}=={row['version']}" for name, row in components.items()}
    project = tomllib.loads((root / 'pyproject.toml').read_text())
    require_equal(project['project']['version'], version, 'pyproject.toml')
    require_equal(project['tool']['culsma']['local-wheels'][HAMILTON],
                  components[HAMILTON]['sha256'], 'Hamilton wheel')
    language = components['culsma']['version']
    if f'culsma>={language},<1.1' not in project['project']['dependencies']:
        raise ValueError('pyproject.toml: incorrect Culsma dependency')
    extras = project['project']['optional-dependencies']
    for extra, name in [('simulator', SIMULATOR), ('hamilton', HAMILTON)]:
        require_equal(extras[extra], [pins[name]], extra)
    require_equal((root / 'requirements/release-downloads.txt').read_text().splitlines(),
                  [pins['culsma'], pins[SIMULATOR]], 'release-downloads.txt')
    flutter = version.replace('rc', '-rc.') + '+' + str(release['desktop_build'])
    for filename, expected in [('frontend/console/pubspec.yaml', flutter), ('CITATION.cff', f'"{version}"')]:
        lines = (root / filename).read_text().splitlines()
        require_equal([s for s in lines if s.startswith('version:')], ['version: ' + expected], filename)

    desktop = root / 'tools/desktop'
    lock = json.loads((desktop / 'dependencies-lock.json').read_text())
    require_equal(lock['project_version'], version, 'dependencies-lock.json')
    for env in ('simulator', 'mcp'):
        rows = lock['environments'][env]
        for name in (['culsma', SIMULATOR] if env == 'simulator' else ['culsma']):
            matches = [r for r in rows if r['name'] == name]
            pin = components[name]
            require_equal(matches, [dict(name=name, version=pin['version'], sha256=pin['sha256'])], f'{env}/{name}')
        expected = [f"{r['name']}=={r['version']} --hash=sha256:{r['sha256']}" for r in rows]
        file = desktop / f'{env}-requirements.txt'
        lines = [s for s in file.read_text().splitlines() if s and not s.startswith('#')]
        require_equal(sorted(lines), sorted(expected), file.name)
    mcp, = [r['version'] for r in lock['environments']['mcp'] if r['name'] == 'mcp']
    require_equal(mcp, release['mcp_version'], 'MCP lock')
    require_equal(extras['mcp'], ['mcp==' + mcp], 'mcp')
    return release


def check_windows_sources(release, sources, wheels):
    components = release['components']
    for key, expected in [('os_version', release['os_version']),
                          ('mcp_version', release['mcp_version']),
                          ('culsma_version', components['culsma']['version']),
                          ('hamilton_version', components[HAMILTON]['version']),
                          ('culsma', components['culsma']['commit'])]:
        require_equal(sources.get(key), expected, 'Windows source manifest ' + key)
    core = components['culsma']
    check_wheel(wheels, 'culsma', core['version'], core['sha256'])
    check_wheel(wheels, 'culsma-os', release['os_version'])


def check_wheels(release, directory):
    verified = {'culsma-os': check_wheel(directory, 'culsma-os', release['os_version'])}
    for name, pin in release['components'].items():
        verified[name] = check_wheel(directory, name, pin['version'], pin['sha256'])
    return verified


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheels', type=Path, help='Directory with the four candidate wheels')
    args = parser.parse_args()
    result = check_release()
    if args.wheels:
        result['wheels'] = check_wheels(result, args.wheels)
    print(json.dumps(result, indent=2))
