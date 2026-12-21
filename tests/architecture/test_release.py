"""Candidate drift must be reported before a product is installed."""
from hashlib import sha256
import shutil
from zipfile import ZipFile

import pytest

from tests.support.paths import ROOT
from tools.check_release import HAMILTON, check_release, check_wheel, check_windows_sources, wheel_name


@pytest.fixture
def checkout(tmp_path):
    for name in ('pyproject.toml', 'CITATION.cff', 'frontend/console/pubspec.yaml',
                 'requirements/release-downloads.txt', 'tools/distribution/release.json',
                 'tools/desktop/dependencies-lock.json', 'tools/desktop/simulator-requirements.txt',
                 'tools/desktop/mcp-requirements.txt'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return tmp_path


def test_candidate_pins_and_build_inputs_agree():
    release = check_release()
    assert release['os_version'] in (ROOT / 'CHANGELOG.md').read_text().splitlines()[2]


@pytest.mark.parametrize('name', [
    'tools/desktop/mcp-requirements.txt',
    'tools/desktop/simulator-requirements.txt',
    'tools/desktop/dependencies-lock.json',
    'requirements/release-downloads.txt',
    'frontend/console/pubspec.yaml',
    'CITATION.cff',
    'pyproject.toml',
])
def test_old_version_or_hash_is_rejected(checkout, name):
    release = check_release(checkout)
    path = checkout / name
    old = path.read_text()
    if name == 'pyproject.toml':
        token = release['components'][HAMILTON]['sha256']
    elif name.startswith('frontend'):
        token = '+' + str(release['desktop_build'])
    elif name == 'CITATION.cff':
        token = release['os_version']
    else:
        token = release['components']['culsma']['version']
    assert token in old
    path.write_text(old.replace(token, '0', 1))
    with pytest.raises(ValueError):
        check_release(checkout)


def make_wheel(directory, name, version, embedded=None):
    path = directory / wheel_name(name, version)
    with ZipFile(path, 'w') as archive:
        archive.writestr('package.dist-info/METADATA', f'Name: {name}\nVersion: {embedded or version}\n')
    return sha256(path.read_bytes()).hexdigest()


def test_wheel_content_and_identity_are_checked(tmp_path):
    pin = make_wheel(tmp_path, 'culsma', '1.0.0')
    assert check_wheel(tmp_path, 'culsma', '1.0.0', pin)['sha256'] == pin
    with pytest.raises(ValueError, match='culsma-1.0.0'):
        check_wheel(tmp_path, 'culsma', '1.0.0', '0' * 64)
    pin = make_wheel(tmp_path, 'culsma', '1.0.0', embedded='0.1')
    with pytest.raises(ValueError, match='0.1'):
        check_wheel(tmp_path, 'culsma', '1.0.0', pin)
    make_wheel(tmp_path, 'culsma', '0.1')
    with pytest.raises(ValueError, match='culsma-0.1'):
        check_wheel(tmp_path, 'culsma', '1.0.0', pin)


def test_windows_build_matches_the_selected_language_commit(tmp_path):
    release = check_release()
    core = release['components']['culsma']
    core['sha256'] = make_wheel(tmp_path, 'culsma', core['version'])
    make_wheel(tmp_path, 'culsma-os', release['os_version'])
    sources = dict(os_version=release['os_version'], mcp_version=release['mcp_version'],
                   hamilton_version=release['components'][HAMILTON]['version'],
                   culsma_version=core['version'], culsma=core['commit'])
    check_windows_sources(release, sources, tmp_path)
    for key in sources:
        with pytest.raises(ValueError, match=key):
            check_windows_sources(release, {**sources, key: 'stale'}, tmp_path)
