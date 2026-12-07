"""Inspect and unpack release wheels without executing installers or contacting a registry."""
import base64
import configparser
import csv
from email.parser import BytesParser
from hashlib import sha256
from importlib import metadata
import io
from pathlib import Path, PurePosixPath
import platform
import re
import zipfile
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.tags import sys_tags


# Distribution ownership prevents a driver wheel replacing another component's code.
OWNERS = {
    'culsma': ('culsma',),
    'culsma-os': ('culsma_os',),
    'culsma-driver-hamilton': ('culsma_driver_hamilton', 'culsma_hamilton_os'),
    'culsma-opentrons-simulator': ('culsma_opentrons',),
}


def inspect_wheel(path, expected_sha256):
    path = Path(path)
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError('UPDATE_WHEEL_HASH_MISMATCH')
    name, version, _, tags = parse_wheel_filename(path.name)
    if name not in OWNERS:
        raise ValueError('UPDATE_COMPONENT_UNSUPPORTED')
    if not tags.intersection(sys_tags()):
        raise ValueError('UPDATE_WHEEL_PLATFORM_MISMATCH')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or len({n.casefold() for n in names}) != len(names):
            raise ValueError('UPDATE_DUPLICATE_WHEEL_MEMBER')
        metadata_names = [n for n in names if n.count('/') == 1 and n.endswith('.dist-info/METADATA')]
        if len(metadata_names) != 1:
            raise ValueError('UPDATE_WHEEL_METADATA_INVALID')
        dist_info = metadata_names[0].split('/')[0]
        message = BytesParser().parsebytes(archive.read(metadata_names[0]))
        if canonicalize_name(message['Name']) != name or message['Version'] != str(version):
            raise ValueError('UPDATE_WHEEL_IDENTITY_MISMATCH')
        wheel = BytesParser().parsebytes(archive.read(dist_info + '/WHEEL'))
        if wheel['Root-Is-Purelib'] != 'true':
            raise ValueError('UPDATE_NATIVE_COMPONENT_REQUIRES_INSTALLER')
        records = {row[0]: row[1:] for row in csv.reader(io.StringIO(archive.read(dist_info + '/RECORD').decode()))}
        hashes = {}
        for info in archive.infolist():
            member = PurePosixPath(info.filename)
            if (member.is_absolute() or '..' in member.parts or '\\' in info.filename or ':' in info.filename
                    or (info.external_attr >> 16) & 0o170000 == 0o120000
                    or member.parts[0] not in (*OWNERS[name], dist_info)
                    or member.suffix in ('.pth', '.pyc')):
                raise ValueError('UPDATE_WHEEL_MEMBER_INVALID')
            if info.is_dir():
                continue
            content = archive.read(info)
            recorded = records.get(info.filename)
            if recorded is None:
                raise ValueError('UPDATE_WHEEL_RECORD_MISSING')
            if info.filename != dist_info + '/RECORD':
                expected = 'sha256=' + base64.urlsafe_b64encode(sha256(content).digest()).decode().rstrip('=')
                if recorded != [expected, str(len(content))]:
                    raise ValueError('UPDATE_WHEEL_RECORD_MISMATCH')
            hashes[info.filename] = sha256(content).hexdigest()
        entrypoints = {}
        if dist_info + '/entry_points.txt' in names:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(archive.read(dist_info + '/entry_points.txt').decode())
            entrypoints = {section: dict(parser[section]) for section in parser.sections()}
        return {'name': name, 'version': str(version), 'sha256': digest,
                'requires_python': message.get('Requires-Python', ''),
                'requires_dist': message.get_all('Requires-Dist', []),
                'entry_points': entrypoints, 'inventory': hashes}


def validate_dependencies(packages, installed=None):
    check_installed_requirements = installed is None
    if installed is None:
        installed = {}
        for dist in metadata.distributions():
            installed.setdefault(canonicalize_name(dist.metadata['Name']), dist.version)
    versions = {**installed, **{name: p['version'] for name, p in packages.items()}}
    checked = dict(packages)
    if check_installed_requirements:
        for dist in metadata.distributions():
            name = canonicalize_name(dist.metadata['Name'])
            if name in OWNERS and name not in checked:
                checked[name] = {'version': dist.version, 'requires_python': dist.metadata.get('Requires-Python', ''), 'requires_dist': [r for r in dist.requires or [] if canonicalize_name(Requirement(r).name) in packages]}
    for name, package in checked.items():
        if package['requires_python'] and platform.python_version() not in SpecifierSet(package['requires_python']):
            raise ValueError('UPDATE_PYTHON_INCOMPATIBLE: ' + name)
        for raw in package['requires_dist']:
            requirement = Requirement(raw)
            if requirement.marker and not requirement.marker.evaluate({'extra': ''}):
                continue
            dep = canonicalize_name(requirement.name)
            if dep not in versions or not requirement.specifier.contains(versions[dep], prereleases=True):
                raise ValueError('UPDATE_DEPENDENCY_INCOMPATIBLE: ' + name + ' requires ' + raw)
            if requirement.url:
                # URL-only dependencies need their pinned artifact, not a guessed version.
                match = re.search(r'#sha256=([a-f0-9]{64})$', requirement.url)
                if not match or packages.get(dep, {}).get('sha256') != match[1]:
                    raise ValueError('UPDATE_DEPENDENCY_ARTIFACT_REQUIRED: ' + dep)
