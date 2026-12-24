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

from dependency_report import BACKPORT_SHA256, REVIEWED_ADVISORIES, SourceError, fetch_json
from release_policy import latest_stable_version
from release_sbom import BOOKWORM, CPU, RUNTIME_SOURCES, WOLFI, hashes, runtime_packages
from release_signing import REPO, verify

IMAGE = 'docker.io/juanfontes/curlimp'
# Generic PURLs do not encode NVD vendors. Supply known vendor/product names
# on the scanner copy, with Grype's heuristic fallback for the other inputs.
CPE = {'boringssl': 'google:boringssl', 'brotli': 'google:brotli', 'curl': 'haxx:curl',
       'libidn2': 'gnu:libidn2', 'ngtcp2': 'tatsuhiro-t:ngtcp2', 'zstd': 'facebook:zstandard'}
NATIVE = {'boringssl', 'brotli', 'c-ares', 'curl', 'libpsl', 'nghttp2', 'nghttp3', 'ngtcp2', 'zlib', 'zstd'}

# Manual review baseline for v0.5.6. These are change detectors, never Grype dispositions.
WOLFI_FEED = 'https://packages.wolfi.dev/os/security.json'
GCC_PACKAGES = ('libstdc++', 'libgcc')
GCC_ADVISORIES = ('CVE-2026-95619', 'CVE-2026-102010')
BORINGSSL_ADVISORY = 'CVE-2018-12440'
BORINGSSL_INPUTS = ('156c7b75ae9b8c3b3f847acf264f17594c3859fb',
                    '450e169b284697c6eafe523cb7679f4221fbe1a0993f773a566c33b188762844',
                    'c8852fe2814b8f75d150af9c5c2edc6e2fc42b53b6329e2c01699377fe44c795')
ADVISORY_SCOPE = {
    'CVE-2026-95619': 'af49b563c77c8e824d5c07fd0d766dedab43b3a34c7896ca4d23de9256b32eae',
    'CVE-2026-102010': '9fe931a9ff750c3568d69219572960e430b5720429ba618097422982fcccc7bf',
    'CVE-2018-12440': 'e3a6ed76bab9e99f6f1b22a9fb35a76fdfc922b9f9f25bc154f16c59042cff6f',
}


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
    lines = ['## Grype matches', '',
             f'**{len(pending)} High/Critical IDs with a fix or unknown status require review.** '
             + ', '.join(sorted(pending)), '',
             f'**{len(warnings)} High/Critical IDs have no listed fix and require review.** ' + ', '.join(sorted(warnings)),
             '', '| Severity | Advisory | Component | Version | Fix | Assessment | Platforms |',
             '| --- | --- | --- | --- | --- | --- | --- |']
    for fields, platforms in rows.items():
        lines.append('| ' + ' | '.join((*fields, ', '.join(platforms))) + ' |')
    return lines


def advisory_record(identifier):
    _, year, number = identifier.split('-')
    url = f'https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/{year}/{number[:-3]}xxx/{identifier}.json'
    record = fetch_json(url, '')
    meta = record['cveMetadata']
    cna = record['containers']['cna']
    if meta['cveId'] != identifier or meta['state'] != 'PUBLISHED' or not meta['dateUpdated'] or \
            any(not isinstance(cna[key], list) or not cna[key] for key in ('descriptions', 'affected')):
        raise ValueError(f'Incomplete CVE record for {identifier}')
    scope = {key: cna.get(key) for key in ('descriptions', 'affected', 'metrics')}
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return dict(source=url, record=record, scope_sha256=digest)


def wolfi_fixes():
    """Check the source package and both shipped APK names, without ordering unrelated distro versions."""
    feed = fetch_json(WOLFI_FEED, '')
    if feed['reponame'] != 'wolfi' or not isinstance(feed['archs'], list) or not {'x86_64', 'aarch64'}.issubset(feed['archs']):
        raise ValueError('Incomplete Wolfi architecture coverage')
    packages = {}
    for entry in feed['packages']:
        package = entry['pkg']
        name = package['name']
        if name in ('gcc', *GCC_PACKAGES):
            fixes = package['secfixes']
            if name in packages or not isinstance(fixes, dict) or not fixes:
                raise ValueError('Invalid Wolfi GCC package')
            for version, advisories in fixes.items():
                if not version or not isinstance(advisories, list) or not advisories or \
                        not all(isinstance(item, str) and item.split() for item in advisories):
                    raise ValueError('Invalid Wolfi GCC fix information')
            packages[name] = fixes
    if 'gcc' not in packages:
        raise ValueError('Missing Wolfi GCC source package')
    return dict(source=WOLFI_FEED, archs=feed['archs'], secfixes=packages)


def watch_changes(identifier, inputs, evidence):
    changes = []
    record = evidence['records'].get(identifier)
    if not record:
        changes.append('CVE record unavailable')
    elif record['scope_sha256'] != ADVISORY_SCOPE[identifier]:
        changes.append('CVE scope changed')
    if identifier in GCC_ADVISORIES:
        if any(item['version'] != '16.2.0-r5' for item in inputs.values()):
            changes.append('APK revision changed')
        if 'wolfi' not in evidence:
            changes.append('Wolfi feed unavailable')
        elif any(identifier in item.split() for package in evidence['wolfi']['secfixes'].values()
                 for aliases in package.values() for item in aliases):
            changes.append('Wolfi lists a fix')
    else:
        pin = inputs['boringssl']
        props = properties(pin)
        if (pin['version'], props['curlimp:source_archive_sha256'], props['curlimp:patch_sha256']) != BORINGSSL_INPUTS:
            changes.append('BoringSSL inputs changed')
    return changes


def watch_advisories(output, lines, distro, inventories):
    """Report gaps per signed inventory even when Grype returns no matches."""
    identifiers = (*GCC_ADVISORIES, BORINGSSL_ADVISORY) if distro == WOLFI else (BORINGSSL_ADVISORY,)
    lines.extend(['', '## Manual applicability checks', '',
                  '**These advisories remain open for review even without a Grype match.** '
                  'A Git revision needs source review. A Wolfi fix entry needs package and build review.', '',
                  '| Advisory | Platform | Signed inputs | Grype match | Assessment |',
                  '| --- | --- | --- | --- | --- |'])
    evidence = dict(records={}, checks=[], errors=[])
    changed = set()
    if distro == WOLFI:
        try:
            evidence['wolfi'] = wolfi_fixes()
        except (SourceError, KeyError, ValueError, TypeError) as error:
            evidence['errors'].append(f'Wolfi GCC: {error}')
    for identifier in identifiers:
        try:
            evidence['records'][identifier] = advisory_record(identifier)
        except (SourceError, KeyError, ValueError, TypeError) as error:
            evidence['errors'].append(f'{identifier}: {error}')
        gcc = identifier in GCC_ADVISORIES
        for platform, (components, matches) in inventories.items():
            if gcc and not platform.startswith('linux-'):
                continue
            names = GCC_PACKAGES if gcc else ('boringssl',)
            inputs = {name: components[name] for name in names}
            matched = sorted({m['artifact']['name'] for m in matches if m['artifact']['name'] in inputs
                              for advisory in (m['vulnerability'], *(m.get('relatedVulnerabilities') or []))
                              if advisory['id'] == identifier})
            reasons = watch_changes(identifier, inputs, evidence)
            if reasons:
                changed.add(identifier)
            evidence['checks'].append(dict(id=identifier, platform=platform, inputs=inputs,
                                           grype_matches=matched, changes=reasons))
            versions = ', '.join(f"{name} `{item['version']}`" for name, item in inputs.items())
            link = f'[{identifier}](https://www.cve.org/CVERecord?id={identifier})'
            lines.append(f"| {link} | {platform} | {versions} | {', '.join(matched) or 'None'} | "
                         f"{', '.join(reasons) or 'Manual review'} |")
    (output / 'advisory-watch.json').write_text(json.dumps(evidence, indent=2) + '\n')
    if evidence['errors']:
        raise ValueError('Incomplete advisory checks: ' + ', '.join(evidence['errors']))
    if changed:
        print('::error::Advisory evidence changed. Review ' + ', '.join(sorted(changed)))
    else:
        print('::warning::Manual applicability checks remain open for ' + ', '.join(identifiers))
    return changed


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
    inventories = {}
    pending, warnings = set(), set()
    for platform in CPU:
        details, components, matches = scan(directory, output, platform, version, revision, image, distro)
        inventories[platform] = components, matches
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
    changed = watch_advisories(output, lines, distro, inventories)
    return 2 if pending or changed else 0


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
