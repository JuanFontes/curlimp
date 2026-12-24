#!/usr/bin/env python3
"""Sign one checksum manifest covering all tested archives and their CycloneDX inventories."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile

import release_sbom
from release_policy import parse_version
from release_version import release_version

REPO = 'JuanFontes/curlimp'
WORKFLOW = f'{REPO}/.github/workflows/release.yml@refs/heads/main'
ISSUER = 'https://token.actions.githubusercontent.com'
MANIFEST = 'SHA256SUMS'
BUNDLE = MANIFEST + '.sigstore.json'


def manifest(directory, signed, *, version=None):
    # A scheduled scan may verify an older published release than the checkout.
    if version is None:
        version = release_version()
    parse_version(version)
    names = {f'curlimp-{version}-{platform}.{suffix}'
             for platform in release_sbom.CPU for suffix in ('tar.gz', 'cdx.json')}
    expected = names | {MANIFEST}
    if signed:
        expected.add(BUNDLE)
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError('Unexpected or missing release files')
    lines = []
    for name in sorted(expected):
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f'Expected a non-empty regular file for {name}')
        if name in names:
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            lines.append(f'{digest}  {name}\n')
    return ''.join(sorted(lines)).encode('ascii')


def verify(directory, revision, *, version=None):
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid source revision')
    if manifest(directory, signed=True, version=version) != (directory / MANIFEST).read_bytes():
        raise ValueError('Archive or SBOM checksums differ from the manifest')
    subprocess.run(['cosign', 'verify-blob', '--bundle', BUNDLE,
                    '--certificate-identity', f'https://github.com/{WORKFLOW}',
                    '--certificate-oidc-issuer', ISSUER,
                    '--certificate-github-workflow-sha', revision,
                    MANIFEST], cwd=directory, check=True)


def sign(directory, revision):
    if os.getenv('GITHUB_WORKFLOW_REF') != WORKFLOW or os.getenv('GITHUB_SHA') != revision \
            or os.getenv('GITHUB_EVENT_NAME') != 'workflow_dispatch':
        raise ValueError('Signing requires the manual main-branch release workflow')
    # The generator validates the existing three-archive manifest and all provenance.
    release_sbom.generate(directory, revision)
    (directory / MANIFEST).write_bytes(manifest(directory, signed=False))
    subprocess.run(['cosign', 'sign-blob', '--yes', '--oidc-provider', 'github-actions',
                    '--bundle', BUNDLE, MANIFEST], cwd=directory, check=True)
    verify(directory, revision)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('sign', 'verify'))
    parser.add_argument('--release-dir', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    try:
        (sign if args.action == 'sign' else verify)(args.release_dir, args.revision)
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        sys.exit(f'Release {args.action} failed: {error}')
