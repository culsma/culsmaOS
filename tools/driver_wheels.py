"""Use the same verified Hamilton wheel for both desktop products."""
from hashlib import sha256
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit


def hamilton_pin():
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))
    dependency, = metadata['project']['optional-dependencies']['hamilton']
    if ' @ ' in dependency:
        name, url = dependency.split(' @ ')
        asset = urlsplit(url)
        filename = Path(asset.path).name
        digest = asset.fragment.removeprefix('sha256=')
        if not asset.fragment.startswith('sha256='):
            raise ValueError('Invalid Hamilton release pin')
    else:
        name, version = dependency.split('==')
        filename = f'culsma_driver_hamilton-{version}-py3-none-any.whl'
        digest = metadata['tool']['culsma']['local-wheels'][name]
        url = None
    if name != 'culsma-driver-hamilton' or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Invalid Hamilton release pin')
    return {'url': url, 'filename': filename, 'sha256': digest}


def verify_hamilton(wheel, release):
    if (wheel.name != release['filename'] or not wheel.is_file()
            or sha256(wheel.read_bytes()).hexdigest() != release['sha256']):
        raise ValueError('Hamilton wheel does not match the pinned release')
