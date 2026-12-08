"""Validate the actual Core wheel boundary (#6777), not the discovery config."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import sys
from zipfile import ZipFile

REQUIRED = {
    'cifereca/__init__.py',
    'cifereca/core/__init__.py',
    'cifereca/plugins/__init__.py',
    'cifereca/cli.py',
    'cifereca/builtin_ui/cifereca-plugin.json',
    'cifereca/plugin-release.json',
    'cifereca/retired-plugin-packages.json',
    'cifereca/core/PROVIDER-DEVELOPMENT.md',
    'cifereca/_build_identity.json',
}


def validate_wheel(path: Path) -> int:
    parts = path.name.split('-')
    if path.suffix != '.whl' or len(parts) < 5 or parts[0] != 'cifereca':
        raise ValueError(f'not a Cifereca Core wheel: {path.name}')
    dist_info = '-'.join(parts[:2]) + '.dist-info'
    with ZipFile(path) as archive:
        names = archive.namelist()
    if len(set(names)) != len(names):
        raise ValueError('duplicate Core wheel member')
    foreign = []
    for name in names:
        clean = name.rstrip('/')
        segments = clean.split('/')
        if (not clean or '\\' in name or any(p in ('', '.', '..') for p in segments)
                or PurePosixPath(clean).is_absolute()
                or segments[0] not in ('cifereca', dist_info)
                or (len(segments) == 1 and not name.endswith('/'))
                or (name.endswith('/cifereca-plugin.json')
                    and name != 'cifereca/builtin_ui/cifereca-plugin.json')):
            foreign.append(name)
    if foreign:
        raise ValueError(f'{len(foreign)} foreign wheel entries: {foreign[:10]}')
    required = REQUIRED | {f'{dist_info}/{p}' for p in ('METADATA', 'WHEEL', 'RECORD', 'entry_points.txt')}
    missing = required.difference(names)
    if missing:
        raise ValueError(f'missing Core wheel entries: {sorted(missing)}')
    return len(names)


if __name__ == '__main__':
    wheel = Path(sys.argv[1])
    count = validate_wheel(wheel)
    print(f'Core wheel inventory PASS: {count} entries, 0 foreign entries, '
          f'{wheel.stat().st_size} bytes, sha256={hashlib.sha256(wheel.read_bytes()).hexdigest()}')
