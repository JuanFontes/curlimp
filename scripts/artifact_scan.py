#!/usr/bin/env python3
"""Verify and scan published native bundles and compare both Docker runtime filesystems."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile

from dependency_report import BACKPORT_SHA256, REVIEWED_ADVISORIES
from release_policy import latest_stable_version
from release_sbom import BOOKWORM, CPU, RUNTIME_SOURCES, WOLFI, hashes, runtime_packages
from release_signing import REPO, verify

IMAGE = 'docker.io/juanfontes/curlimp'
# Generic PURLs do not encode NVD vendors. Supply known vendor/product names
# on the scanner copy, with Grype's heuristic fallback for the other inputs.
CPE = {'boringssl': 'google:boringssl', 'brotli': 'google:brotli', 'curl': 'haxx:curl',
       'libidn2': 'gnu:libidn2', 'ngtcp2': 'tatsuhiro-t:ngtcp2', 'zstd': 'facebook:zstandard'}
NATIVE = {'boringssl', 'brotli', 'c-ares', 'curl', 'libpsl', 'nghttp2', 'nghttp3', 'ngtcp2', 'zlib', 'zstd'}


def runtime_distro(recipe):
    """Use the verified release's runtime stage, independent of the compiler image."""
    supported = {('debian:bookworm-slim', 'runtime-debian'): BOOKWORM,
                 ('cgr.dev/chainguard/wolfi-base', 'runtime-wolfi'): WOLFI}
    stages = re.findall(r'^FROM (\S+)@sha256:[0-9a-f]{64} AS (runtime-[\w-]+)$', recipe, re.M)
    if len(stages) != 1 or stages[0] not in supported:
        raise ValueError('Review matching for the new runtime base')
    return supported[stages[0]]


def download(directory, tag):
    if tag and not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
        raise ValueError('Expected a stable release tag')
    # Only gh receives the Actions token. Resolve latest once and use the exact tag thereafter.
    github = os.environ.copy()
    os.environ.pop('GH_TOKEN', None)

    def api(path):
        return subprocess.check_output(['gh', 'api', f'repos/{REPO}/{path}',
                                        '-H', 'Accept: application/vnd.github.raw+json'], env=github, text=True)

    release = json.loads(api(f'releases/tags/{tag}' if tag else 'releases/latest'))
    version = latest_stable_version(release)
    if not version or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) or tag and tag != f'v{version}':
        raise ValueError('Expected a published stable release')
    revision = json.loads(api(f'git/ref/tags/v{version}'))['object']['sha']
    if not re.fullmatch('[0-9a-f]{40}', revision) or revision != release['target_commitish']:
        raise ValueError('Release and tag revisions disagree')
    subprocess.run(['gh', 'release', 'download', f'v{version}', '--repo', REPO, '--dir', directory],
                   env=github, check=True)
    verify(directory, revision, version=version)
    recipe = api(f'contents/docker/Dockerfile.build?ref={revision}')
    distro = runtime_distro(recipe)
    digest = subprocess.check_output(['crane', 'digest', f'{IMAGE}:{version}'], text=True).strip()
    if not re.fullmatch('sha256:[0-9a-f]{64}', digest) or \
            f'Docker image: `juanfontes/curlimp:{version}@{digest}`' not in release['body']:
        raise ValueError('Docker image digest differs from the release notes')
    return version, revision, f'{IMAGE}@{digest}', distro


def filesystem(path, prefix=''):
    """Compare file contents and links without extracting or running either artifact."""
    files = {}
    with tarfile.open(path) as archive:
        for item in archive:
            if item.isdir() or not item.name.startswith(prefix):
                continue
            name = item.name.removeprefix(prefix)
            if name in files or name.startswith('/') or '..' in name.split('/'):
                raise ValueError('Invalid or duplicate runtime path')
            if item.isfile():
                files[name] = hashlib.file_digest(archive.extractfile(item), 'sha256').hexdigest()
            elif item.issym():
                # package-release.py makes absolute symlinks relative to the runtime root.
                files[name] = posixpath.normpath(posixpath.join('/', posixpath.dirname(name), item.linkname))
            else:
                raise ValueError('Unexpected runtime file type')
    return files


def check_image(archive, image, platform, distro):
    exported = archive.with_suffix('.docker.tar')
    subprocess.run(['crane', 'export', '--platform', platform.replace('-', '/'), image, exported], check=True)
    prefix = archive.name.removesuffix('.tar.gz') + '/runtime/'
    files = filesystem(archive, prefix)
    if 'usr/local/bin/curlimp' not in files or filesystem(exported) != files:
        raise ValueError(f'{platform}: Docker files differ from the signed runtime')
    with tarfile.open(archive) as bundle:
        packages = bundle.extractfile(prefix + 'opt/native/runtime-packages.txt').read().decode()
    return runtime_packages(packages, platform.split('-')[1], distro), len(files)


def properties(component):
    return {p['name']: p['value'] for p in component['properties']}


def prepare(document, archive, platform, version, revision, packages, distro):
    """Bind the scanner input to the verified archive and its packaged OS inventory."""
    app = document['metadata']['component']
    props = properties(app)
    with archive.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if props['curlimp:archive'] != archive.name or app['hashes'] != hashes(digest):
        raise ValueError(f'{platform}: SBOM names a different archive or digest')
    if document['bomFormat'] != 'CycloneDX' or app['version'] != version or \
            props['curlimp:platform'] != platform or props['curlimp:revision'] != revision:
        raise ValueError(f'{platform}: invalid SBOM identity')
    components = {item['name']: item for item in document['components']}
    required = NATIVE | {'libcurl-impersonate'}
    sources = {}
    if platform.startswith('linux-'):
        sources = RUNTIME_SOURCES[distro]
        required |= {'libidn2', *sources}
    if set(components) != required or len(components) != len(document['components']):
        raise ValueError(f'{platform}: review changed or incomplete SBOM coverage')
    if {k: components[k] for k in sources} != {p['name']: p for p in packages}:
        raise ValueError(f'{platform}: runtime packages differ from the signed archive')
    for name, component in components.items():
        pin = component['version']
        if not pin:
            raise ValueError(f'{platform}: empty version for {name}')
        # Wolfi PURLs already include the APK origin. Older Debian SBOMs omit it.
        if distro == BOOKWORM and name in sources and sources[name] != name:
            component['purl'] += '&upstream=' + sources[name]
        elif name in CPE:
            component['cpe'] = f'cpe:2.3:a:{CPE[name]}:{pin}:*:*:*:*:*:*:*'
    return components


def review(match, components):
    """Keep reviewed matches visible. Reopen triage on changed inputs or descriptions."""
    advisory, artifact = match['vulnerability'], match['artifact']
    name = artifact['name']
    if name not in ('nghttp2', 'ngtcp2') or advisory['namespace'] != 'nvd:cpe':
        return None
    source = properties(components[name])
    manifest = properties(components['libcurl-impersonate'])['curlimp:vendor_manifest_sha256']
    if manifest != 'd85136c6a61ec32ad2ff6ce113ee438f114363c40bde8f81c7b47b19af4c94fb':
        return None
    scope = hashlib.sha256(advisory['description'].encode()).hexdigest()
    if name == 'ngtcp2':
        recipe = REVIEWED_ADVISORIES['ngtcp2', 'GHSA-f523-465f-8c8f']
        if (artifact['version'] == recipe['pin'] and advisory['id'] == 'CVE-2026-40170'
                and scope == 'c0940bcb7f6368be465a32ee266c83255fdef76289ae5f37d87d84efc506b493'
                and source.get('curlimp:source_archive_sha256') == recipe['source_sha256']
                and source.get('curlimp:patch_sha256') == recipe['files']['patches/ngtcp2.patch']):
            return 'Reviewed qlog backport in ngtcp2.patch'
        return None
    if artifact['version'] != '1.63.0' or \
            source.get('curlimp:source_archive_sha256') != '607b174554d22a828bc532d1d734fe0f729b5d5ed207f2f12e96a62e83f29c55' or \
            source.get('curlimp:patch_sha256') != BACKPORT_SHA256:
        return None
    if advisory['id'] == 'CVE-2026-27135' and scope == '24741f996f001a4fd58593bb8fa118f10cb1a39fdba0012064ab04d0a95eddc4':
        return 'Reviewed upstream backport in nghttp2.patch'
    if advisory['id'] == 'CVE-2026-58055' and scope == '03662cb29c140c3a74179447fe3553a72873c6a22447db733539b6dc96c8e055':
        return 'Reviewed nghttpx proxy issue, library-only build'
    return None


def scan(directory, output, platform, version, revision, image, distro):
    stem = directory / f'curlimp-{version}-{platform}'
    document = json.loads(Path(f'{stem}.cdx.json').read_text())
    linux = platform.startswith('linux-')
    archive = Path(f'{stem}.tar.gz')
    packages, count = check_image(archive, image, platform, distro) if linux else ([], 0)
    components = prepare(document, archive, platform, version, revision, packages, distro)
    target = output / f'{platform}.input.cdx.json'
    target.write_text(json.dumps(document, indent=2) + '\n')
    command = ['grype', f'sbom:{target}', '--add-cpes-if-none', '-o', 'json']
    if linux:
        command += ['--distro', distro]
    report = output / f'{platform}.grype.json'
    result = json.loads(subprocess.check_output(command))
    result['descriptor'].pop('configuration', None)
    report.write_text(json.dumps(result, indent=2) + '\n')
    status = result['descriptor']['db']['status']
    if status['valid'] is not True or not isinstance(result['matches'], list) or \
            linux and (result['distro']['name'], result['distro']['version']) != tuple(distro.split(':')):
        raise ValueError(f'{platform}: incomplete Grype scan')
    details = f"{platform} • {len(components)} components • Grype {result['descriptor']['version']} • DB {status['built']}"
    if linux:
        details += f' • {distro} • {count} Docker files and links matched'
    return details, components, result['matches']


def summarize(rows, pending, warnings):
    lines = [f'**{len(pending)} High/Critical IDs with a fix or unknown status require review.** '
             + ', '.join(sorted(pending)), '',
             f'**{len(warnings)} High/Critical IDs have no listed fix and require review.** ' + ', '.join(sorted(warnings)),
             '', '| Severity | Advisory | Component | Version | Fix | Assessment | Platforms |',
             '| --- | --- | --- | --- | --- | --- | --- |']
    for fields, platforms in rows.items():
        lines.append('| ' + ' | '.join((*fields, ', '.join(platforms))) + ' |')
    return lines


def run(directory, output, tag, lines):
    version, revision, image, distro = download(directory, tag)
    lines.extend([f'Verified signed release v{version} at `{revision}`.', '',
                  f'Docker index from release notes (outside signature scope): `{image}`.', '',
                  'Scanner copies add CPEs and missing package origins. Matches require applicability review, '
                  'especially source packages, patched code and Git pins. Host libraries and unrecorded inputs are excluded.', ''])
    if distro == WOLFI:
        lines.extend(['The [Wolfi APK feed](https://oss.anchore.com/docs/capabilities/apk/) can omit advisories '
                      'without published fixes. Review upstream advisories separately.', ''])
    rows = defaultdict(list)
    pending, warnings = set(), set()
    for platform in CPU:
        details, components, matches = scan(directory, output, platform, version, revision, image, distro)
        lines.append('- ' + details)
        for match in matches:
            advisory, artifact = match['vulnerability'], match['artifact']
            name, pin = artifact['name'], artifact['version']
            if components[name]['version'] != pin:
                raise ValueError(f'{platform}: unexpected matched version for {name}')
            severity, identifier = advisory['severity'], advisory['id']
            fix = advisory['fix']
            state = fix['state'] or 'unknown'
            if not isinstance(fix['versions'], list) or severity not in (
                    'Unknown', 'Negligible', 'Low', 'Medium', 'High', 'Critical'):
                raise ValueError(f'Invalid Grype severity or fix information for {identifier}')
            reviewed = review(match, components)
            if severity in ('High', 'Critical') and not reviewed:
                if state in ('not-fixed', 'wont-fix') and not fix['versions']:
                    warnings.add(identifier)
                else:
                    pending.add(identifier)
            rows[(severity, identifier, name, pin, ', '.join(fix['versions']) or state,
                  reviewed or 'Review applicability')].append(platform)
    lines.extend(['', *summarize(rows, pending, warnings)])
    if warnings:
        print(f'::warning::{len(warnings)} High/Critical advisory IDs have no listed fix. See the artifact report.')
    if pending:
        print(f'::error::{len(pending)} High/Critical advisory IDs have a fix or unknown status. Review required.')
    return 2 if pending else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', default='', help='Stable tag (default: latest stable release)')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    lines = ['# Published artifact vulnerability scan', '']
    try:
        with tempfile.TemporaryDirectory() as temporary:
            return run(Path(temporary), args.output, args.tag, lines)
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        lines.extend(['', '**Incomplete scan.** Check the failing step in the job log.'])
        print(f'Artifact scan failed: {error}', file=sys.stderr)
        return 1
    finally:
        (args.output / 'report.md').write_text('\n'.join(lines) + '\n')


if __name__ == '__main__':
    sys.exit(main())
