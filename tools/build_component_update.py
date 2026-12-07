"""Bundle verified release wheels for the OS software-update MCP/CLI channel."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
from culsma_os.software_updates.packages import inspect_wheel


def build_component_update(wheels, output):
    inspected = [(Path(p), inspect_wheel(p, sha256(Path(p).read_bytes()).hexdigest())) for p in wheels]
    if len({r['name'] for _, r in inspected}) != len(inspected):
        raise ValueError('UPDATE_DUPLICATE_COMPONENT')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    packages = []
    for path, record in inspected:
        shutil.copyfile(path, output / path.name)
        packages.append({'file': path.name, 'sha256': record['sha256']})
    manifest = output / 'update.json'
    manifest.write_text(json.dumps({'schema': 'culsma_software_update_v1', 'packages': packages}, indent=2) + '\n')
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheel', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(build_component_update(args.wheel, args.output))
