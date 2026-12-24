#!/usr/bin/env python3
"""Reject a root Dockerfile whose default runtime differs from the release version."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

from release_version import release_version


def pin_only_change(base, version):
    """Limit the shortcut to a digest-only edit of the existing runtime image."""
    if not base:
        return False
    # Checkout includes HEAD and its parents. A different push base, missing
    # history or an unexpected merge parent requires the full build.
    parents = subprocess.check_output(['git', 'rev-list', '--parents', '-1', 'HEAD']).split()
    if len(parents) < 2 or parents[1] != base.encode():
        return False
    change = subprocess.check_output([
        'git', 'diff', '--raw', '--no-renames', '-z', base, 'HEAD', '--',
    ]).split(b'\0')
    # Require one regular file and no mode changes, additions or deletions.
    if change[1:] != [b'Dockerfile', b''] or not change[0].startswith(b':100644 100644 '):
        return False
    before, after = [subprocess.check_output(['git', 'show', f'{ref}:Dockerfile'])
                     for ref in (base, 'HEAD')]
    if before.count(b'ARG RUNTIME_IMAGE=') != 1 or after.count(b'ARG RUNTIME_IMAGE=') != 1:
        return False
    image = f'ARG RUNTIME_IMAGE=juanfontes/curlimp:{version}'.encode()
    pin = re.compile(rb'^' + re.escape(image) + rb'@sha256:[0-9a-f]{64}$', re.MULTILINE)
    normalized, count = pin.subn(image, after)
    return count == 1 and normalized == pin.sub(image, before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default=release_version())
    parser.add_argument('--dockerfile', type=Path, default=Path(__file__).resolve().parents[1] / 'Dockerfile')
    parser.add_argument('--base', help='Compare HEAD with the expected CI base and set pin-only')
    args = parser.parse_args()
    match = re.search(r'^ARG RUNTIME_IMAGE=juanfontes/curlimp:([^\s@]+)(?:@sha256:[0-9a-f]{64})?$',
                      args.dockerfile.read_text(), re.MULTILINE)
    if not match or match[1] != args.version:
        print(f'Dockerfile default runtime must match release {args.version}', file=sys.stderr)
        return 1
    print(f'Dockerfile runtime matches release {args.version}')
    if args.base is not None:
        pin_only = pin_only_change(args.base, args.version)
        result = f'pin-only={str(pin_only).lower()}'
        print(result)
        if output := os.environ.get('GITHUB_OUTPUT'):
            with open(output, 'a') as stream:
                print(result, file=stream)
    return 0


if __name__ == '__main__':
    sys.exit(main())
