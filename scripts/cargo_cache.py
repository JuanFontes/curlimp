#!/usr/bin/env python3
"""Keep Cargo inputs and outputs together so fresh checkouts do not force recompilation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import native_cache


INPUTS = ('Cargo.toml', 'Cargo.lock', 'build.rs', 'src', 'native', 'completions', 'tests/cli.rs')
MANIFEST = '.cargo-cache.json'


def key(repo, identity):
    return native_cache.fingerprint(repo, INPUTS, identity)


def build_identity(build):
    # The verified native manifest covers the entire installation and SDK identity.
    # The native path is embedded by build.rs and must also match.
    engine = build / 'native' / native_cache.MANIFEST
    return {
        'helper': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'engine': hashlib.sha256(engine.read_bytes()).hexdigest(),
        'path': str(build.resolve()),
        'rust': subprocess.check_output(['rustc', '-vV'], text=True),
        'cargo': subprocess.check_output(['cargo', '-Vv'], text=True),
        'env': {name: os.environ.get(name) for name in
                ('MACOSX_DEPLOYMENT_TARGET', 'CC', 'AR', 'RUSTFLAGS', 'CARGO_ENCODED_RUSTFLAGS')},
    }


def stage(repo, workspace):
    # Copy only the package inputs. Never archive the checkout or Cargo home.
    source = workspace / 'source'
    source.mkdir(parents=True)
    for name in INPUTS:
        path = repo / name
        if path.is_dir():
            shutil.copytree(path, source / name, symlinks=True)
        else:
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, source / name)


def snapshot(workspace, expected):
    if not (workspace / 'target/release/curlimp').is_file():
        raise ValueError('Missing Cargo release binary')
    paths = [p for p in workspace.rglob('*') if p != workspace / MANIFEST]
    return dict(key=expected, files=native_cache.inventory(workspace, paths))


def seal(workspace, expected):
    (workspace / MANIFEST).write_text(json.dumps(snapshot(workspace, expected), sort_keys=True))


def verify(workspace, expected):
    if workspace.is_symlink() or (workspace / MANIFEST).is_symlink():
        raise ValueError('Invalid Cargo cache path')
    if json.loads((workspace / MANIFEST).read_text()) != snapshot(workspace, expected):
        raise ValueError('Cargo workspace differs from the sealed build')


def prepare(repo, workspace, identity):
    if workspace.exists() or workspace.is_symlink():
        try:
            expected = key(repo, identity)
            verify(workspace, expected)
            if native_cache.fingerprint(workspace / 'source', ['.'], identity) != expected:
                raise ValueError('Source snapshot differs from the checkout')
            print('Verified Cargo workspace. Cargo will still check freshness and run tests.')
            return
        except (OSError, ValueError) as exc:
            print(f'Ignoring invalid Cargo workspace ({exc})')
            rejected = Path(tempfile.mkdtemp(prefix='rejected-', dir=workspace.parent))
            workspace.rename(rejected / 'cargo')
    stage(repo, workspace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('key', 'prepare', 'seal'))
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    build = Path(os.environ['RUNNER_TEMP']) / 'macos-build'
    workspace = build / 'cargo'
    identity = build_identity(build)
    if args.action == 'key':
        print(key(repo, identity))
    elif args.action == 'prepare':
        prepare(repo, workspace, identity)
    else:
        seal(workspace, key(repo, identity))


if __name__ == '__main__':
    main()
