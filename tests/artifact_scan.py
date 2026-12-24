#!/usr/bin/env python3
"""Offline release verification, scanner coverage and alert policy checks."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import artifact_scan as scan
import release_sbom as sbom
import release_signing as signing

VERSION = '0.5.5'
SHA = '1' * 40
IMAGE = scan.IMAGE + '@sha256:' + '2' * 64
PACKAGES = ('ca-certificates 20250419~deb12u2\ngcc-12-base:amd64 12.2.0-14+deb12u1\n'
            'libc6:amd64 2.36-9+deb12u15\nlibgcc-s1:amd64 12.2.0-14+deb12u1\nlibstdc++6:amd64 12.2.0-14+deb12u1\n')
WOLFI_PACKAGES = ('ca-certificates 20261118-r0 ca-certificates\nca-certificates-bundle 20261118-r0 ca-certificates\n'
                  'glibc-2.44 2.44-r39 glibc-2.44\nglibc-2.44-locale-posix 2.44-r39 glibc-2.44\n'
                  'ld-linux-2.44 2.44-r39 glibc-2.44\nlibgcc 16.2.0-r5 gcc\nlibstdc++ 16.2.0-r5 gcc\n'
                  'wolfi-baselayout 20230201-r31 wolfi-baselayout\n')


def bundle(path, prefix, cli=b'cli', packages=PACKAGES):
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in [('usr/local/bin/curlimp', cli), ('opt/native/runtime-packages.txt', packages.encode())]:
            item = tarfile.TarInfo(prefix + name)
            item.size = len(data)
            archive.addfile(item, BytesIO(data))
        link = tarfile.TarInfo(prefix + 'bin/cli')
        link.type = tarfile.SYMTYPE
        link.linkname = ('../' if prefix else '/') + 'usr/local/bin/curlimp'
        archive.addfile(link)


def finding(state, severity='High'):
    return {'artifact': {'name': 'curl', 'version': '8.24.0'},
            'vulnerability': {'id': 'CVE-2026-0001', 'severity': severity,
                              'fix': {'state': state, 'versions': ['9'] if state == 'fixed' else []}}}


class ArtifactScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_older_release_verified_independently_of_checkout(self):
        for platform in sbom.CPU:
            for suffix in ('tar.gz', 'cdx.json'):
                (self.root / f'curlimp-{VERSION}-{platform}.{suffix}').write_bytes(b'published')
        for name in (signing.BUNDLE, signing.MANIFEST):
            (self.root / name).write_bytes(b'signed')
        manifest = signing.manifest(self.root, True, version=VERSION)
        (self.root / signing.MANIFEST).write_bytes(manifest)
        with patch.object(signing, 'release_version', return_value='9.0.0'), patch.object(subprocess, 'run') as run:
            signing.verify(self.root, SHA, version=VERSION)
            run.assert_called_once()
            with self.assertRaises(ValueError):
                signing.verify(self.root, SHA)

    def test_refuse_untrusted_tag_and_bad_signature_before_docker_or_scanning(self):
        release = dict(tag_name='v' + VERSION, draft=False, prerelease=False, target_commitish=SHA,
                       published_at='2026-12-01T00:00:00Z')
        with patch.dict(os.environ, GH_TOKEN='read-only'), patch.object(subprocess, 'run'), \
                patch.object(subprocess, 'check_output', side_effect=[json.dumps(release), json.dumps({'object': {'sha': SHA}})]) as api, \
                patch.object(scan, 'verify', side_effect=ValueError('bad signature')) as verify:
            for tag in ['--help', 'v0.1.0-rc.1', '../v0.1.0']:
                with self.assertRaises(ValueError):
                    scan.download(self.root, tag)
            api.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'bad signature'):
                scan.download(self.root, '')
            verify.assert_called_once_with(self.root, SHA, version=VERSION)
            self.assertNotIn('GH_TOKEN', os.environ)
            self.assertEqual(api.call_count, 2)

    def inventory(self, platform, distro=sbom.BOOKWORM):
        stem = self.root / f'curlimp-{VERSION}-{platform}'
        archive = Path(f'{stem}.tar.gz')
        packages = WOLFI_PACKAGES if distro == sbom.WOLFI else PACKAGES
        bundle(archive, stem.name + '/runtime/', packages=packages)
        app = sbom.component('bundle', 'curlimp', VERSION, properties=sbom.properties(
            platform=platform, revision=SHA, archive=archive.name),
            hashes=sbom.hashes(hashlib.sha256(archive.read_bytes()).hexdigest()))
        names = scan.NATIVE | {'libcurl-impersonate'}
        items = []
        if platform.startswith('linux-'):
            names.add('libidn2')
            items = sbom.runtime_packages(packages, platform.split('-')[1], distro)
        items += [sbom.component(name, name, '1.0') for name in names]
        data = dict(bomFormat='CycloneDX', metadata={'component': app}, components=items)
        Path(f'{stem}.cdx.json').write_text(json.dumps(data))
        return archive, data

    def test_docker_files_links_and_debian_source_names(self):
        archive, data = self.inventory('linux-amd64')
        exported = archive.with_suffix('.docker.tar')
        bundle(exported, '')
        with patch.object(subprocess, 'run') as export:
            packages, count = scan.check_image(archive, IMAGE, 'linux-amd64', sbom.BOOKWORM)
            self.assertEqual(count, 3)
            export.assert_called_once_with(['crane', 'export', '--platform', 'linux/amd64', IMAGE, exported], check=True)
            bundle(exported, '', cli=b'changed')
            with self.assertRaisesRegex(ValueError, 'Docker files'):
                scan.check_image(archive, IMAGE, 'linux-amd64', sbom.BOOKWORM)
        with self.assertRaisesRegex(ValueError, 'packages differ'):
            scan.prepare(data, archive, 'linux-amd64', VERSION, SHA, packages[:-1], sbom.BOOKWORM)
        items = scan.prepare(data, archive, 'linux-amd64', VERSION, SHA, packages, sbom.BOOKWORM)
        self.assertTrue(items['libc6']['purl'].endswith('arch=amd64&upstream=glibc'))
        self.assertTrue(items['libstdc++6']['purl'].endswith('arch=amd64&upstream=gcc-12'))
        self.assertIn(':facebook:zstandard:', items['zstd']['cpe'])
        self.assertIn(':tatsuhiro-t:ngtcp2:', items['ngtcp2']['cpe'])

    def test_distro_comes_from_the_pinned_release_runtime_only(self):
        digest = 'a' * 64
        debian = f'FROM debian:bookworm-slim@sha256:{digest} AS runtime-debian'
        wolfi = f'FROM cgr.dev/chainguard/wolfi-base@sha256:{digest} AS runtime-wolfi'
        builder = debian.replace('runtime-debian', 'native-builder')
        self.assertEqual(scan.runtime_distro(debian), 'debian:12')
        self.assertEqual(scan.runtime_distro(builder + '\n' + wolfi), 'wolfi:20230201')
        for recipe in (builder, wolfi.replace('sha256:', ''), wolfi.replace('cgr.dev', 'example.com'),
                       debian.replace('bookworm', 'trixie'), debian + '\n' + wolfi):
            with self.subTest(recipe=recipe), self.assertRaises(ValueError):
                scan.runtime_distro(recipe)

    def test_grype_requires_the_exact_runtime_distribution_and_inventory(self):
        for distro, packages, platform in [('wolfi:20230201', WOLFI_PACKAGES, 'linux-arm64'),
                                           ('debian:12', PACKAGES, 'linux-amd64')]:
            with self.subTest(distro=distro):
                archive, _ = self.inventory(platform, distro)
                bundle(archive.with_suffix('.docker.tar'), '', packages=packages)
                name, version = distro.split(':')
                result = {'descriptor': {'db': {'status': {'valid': True, 'built': 'today'}}, 'version': 'test'},
                          'matches': [], 'distro': {'name': name, 'version': version}}
                with patch.object(subprocess, 'run'), patch.object(subprocess, 'check_output') as grype:
                    grype.return_value = json.dumps(result)
                    _, items, _ = scan.scan(self.root, self.root, platform, VERSION, SHA, IMAGE, distro)
                    self.assertEqual(grype.call_args.args[0][-2:], ['--distro', distro])
                    if name == 'wolfi':
                        self.assertEqual(items['libstdc++']['purl'],
                                         'pkg:apk/wolfi/libstdc%2B%2B@16.2.0-r5?arch=aarch64&distro=wolfi-20230201&upstream=gcc')
                    result['distro']['version'] = ''
                    grype.return_value = json.dumps(result)
                    with self.assertRaisesRegex(ValueError, 'incomplete Grype'):
                        scan.scan(self.root, self.root, platform, VERSION, SHA, IMAGE, distro)
                    other = sbom.BOOKWORM if name == 'wolfi' else sbom.WOLFI
                    with self.assertRaises(ValueError):
                        scan.scan(self.root, self.root, platform, VERSION, SHA, IMAGE, other)
                    self.assertEqual(grype.call_count, 2)

    def test_wolfi_sbom_must_match_signed_binary_architecture_and_source(self):
        archive, data = self.inventory('linux-arm64', sbom.WOLFI)
        packages = sbom.runtime_packages(WOLFI_PACKAGES, 'arm64', sbom.WOLFI)
        gcc = next(item for item in data['components'] if item['name'] == 'libgcc')
        for key, value in [('purl', gcc['purl'].replace('aarch64', 'x86_64')),
                           ('purl', gcc['purl'].replace('&upstream=gcc', '')), ('version', '16.2.0-r4')]:
            with self.subTest(key=key, value=value), patch.dict(gcc, {key: value}), self.assertRaisesRegex(ValueError, 'packages differ'):
                scan.prepare(data, archive, 'linux-arm64', VERSION, SHA, packages, sbom.WOLFI)

    def test_macos_checks_both_archive_and_identity_before_scanning(self):
        archive, data = self.inventory('macos-arm64')
        with self.assertRaisesRegex(ValueError, 'identity'):
            scan.prepare(data, archive, 'macos-arm64', VERSION, '2' * 40, [], sbom.WOLFI)
        with self.assertRaisesRegex(ValueError, 'coverage'):
            scan.prepare({**data, 'components': []}, archive, 'macos-arm64', VERSION, SHA, [], sbom.WOLFI)
        archive.write_bytes(b'other')
        with patch.object(subprocess, 'check_output') as grype, self.assertRaisesRegex(ValueError, 'digest'):
            scan.scan(self.root, self.root, 'macos-arm64', VERSION, SHA, IMAGE, sbom.WOLFI)
        grype.assert_not_called()

    def test_invalid_database_and_scan_errors_fail_closed(self):
        self.inventory('macos-arm64')
        result = {'descriptor': {'db': {'status': {'valid': False}}, 'configuration': {'registry': 'private'}},
                  'matches': []}
        with patch.object(subprocess, 'check_output', side_effect=[json.dumps(result),
                                                                  subprocess.CalledProcessError(1, 'grype')]) as grype:
            for error in (ValueError, subprocess.CalledProcessError):
                with self.assertRaises(error):
                    scan.scan(self.root, self.root, 'macos-arm64', VERSION, SHA, IMAGE, sbom.WOLFI)
            self.assertNotIn('--distro', grype.call_args.args[0])
            self.assertNotIn('private', (self.root / 'macos-arm64.grype.json').read_text())

    def test_nghttp2_review_needs_exact_advisory_and_signed_inputs(self):
        source = '607b174554d22a828bc532d1d734fe0f729b5d5ed207f2f12e96a62e83f29c55'
        manifest = 'd85136c6a61ec32ad2ff6ce113ee438f114363c40bde8f81c7b47b19af4c94fb'
        inputs = {'nghttp2': dict(properties=sbom.properties(source_archive_sha256=source,
                                                             patch_sha256=scan.BACKPORT_SHA256)),
                  'libcurl-impersonate': dict(properties=sbom.properties(vendor_manifest_sha256=manifest))}
        match = {'artifact': dict(name='nghttp2', version='1.63.0'),
                 'vulnerability': dict(id='CVE-2026-27135', namespace='nvd:cpe', description='changed')}
        self.assertIsNone(scan.review(match, inputs))
        with patch.object(hashlib, 'sha256') as digest:
            digest.return_value.hexdigest.return_value = '24741f996f001a4fd58593bb8fa118f10cb1a39fdba0012064ab04d0a95eddc4'
            self.assertIn('backport', scan.review(match, inputs))
            match['vulnerability']['id'] = 'CVE-2026-58055'
            self.assertIsNone(scan.review(match, inputs))
            digest.return_value.hexdigest.return_value = '03662cb29c140c3a74179447fe3553a72873c6a22447db733539b6dc96c8e055'
            self.assertIn('library-only', scan.review(match, inputs))
            for component in inputs.values():
                for prop in component['properties']:
                    with patch.dict(prop, value='replaced'):
                        self.assertIsNone(scan.review(match, inputs))

    def test_ngtcp2_review_reopens_after_changes_to_backport_or_advisory(self):
        recipe = scan.REVIEWED_ADVISORIES['ngtcp2', 'GHSA-f523-465f-8c8f']
        inputs = {'ngtcp2': dict(properties=sbom.properties(
            source_archive_sha256=recipe['source_sha256'], patch_sha256=recipe['files']['patches/ngtcp2.patch'])),
            'libcurl-impersonate': dict(properties=sbom.properties(
                vendor_manifest_sha256='d85136c6a61ec32ad2ff6ce113ee438f114363c40bde8f81c7b47b19af4c94fb'))}
        match = {'artifact': dict(name='ngtcp2', version='1.20.0'),
                 'vulnerability': dict(id='CVE-2026-40170', namespace='nvd:cpe', description='changed')}
        self.assertIsNone(scan.review(match, inputs))
        with patch.object(hashlib, 'sha256') as digest:
            digest.return_value.hexdigest.return_value = 'c0940bcb7f6368be465a32ee266c83255fdef76289ae5f37d87d84efc506b493'
            self.assertIn('qlog', scan.review(match, inputs))
            for component in inputs.values():
                for prop in component['properties']:
                    with patch.dict(prop, value='replaced'):
                        self.assertIsNone(scan.review(match, inputs))

    def test_unknown_or_fixable_high_findings_fail_after_all_platforms(self):
        for state, severity, code in [('fixed', 'High', 2), ('', 'Critical', 2), ('unknown', 'High', 2),
                                      ('not-fixed', 'Critical', 0), ('wont-fix', 'High', 0), ('fixed', 'Medium', 0)]:
            with self.subTest(state=state, severity=severity), patch.object(scan, 'watch_advisories', return_value=set()), \
                    patch.object(scan, 'download', return_value=(VERSION, SHA, IMAGE, sbom.WOLFI)), \
                    patch.object(scan, 'scan', return_value=('ok', {'curl': {'version': '8.24.0'}},
                                                             [finding(state, severity)])) as grype, patch('builtins.print') as log:
                lines = []
                self.assertEqual(scan.run(self.root, self.root, '', lines), code)
                self.assertEqual(grype.call_count, 3)
                self.assertIn('CVE-2026-0001', '\n'.join(lines))
                self.assertIn('linux-amd64, linux-arm64, macos-arm64', '\n'.join(lines))
                if severity != 'Medium':
                    self.assertIn('::error::' if code else '::warning::', log.call_args.args[0])


class AdvisoryWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.distro = sbom.WOLFI
        self.inventories = {}
        for platform in sbom.CPU:
            pin, source, patch_hash = scan.BORINGSSL_INPUTS
            tls = sbom.component('native:boringssl', 'boringssl', pin, properties=sbom.properties(
                source_archive_sha256=source, patch_sha256=patch_hash))
            components = {'boringssl': tls}
            if platform.startswith('linux-'):
                packages = sbom.runtime_packages(WOLFI_PACKAGES, platform.split('-')[1], sbom.WOLFI)
                components.update({item['name']: item for item in packages})
            self.inventories[platform] = components, []
        self.fixes = {'13.2.0-r3': ['CVE-2023-4039']}
        self.feed = dict(reponame='wolfi', archs=['x86_64', 'aarch64'], packages=[dict(pkg=dict(name='gcc', secfixes=self.fixes))])
        self.scope = dict(affected=[dict(product='sample')], descriptions=[dict(lang='en', value='test')], metrics=[])
        digest = hashlib.sha256(json.dumps(self.scope, sort_keys=True).encode()).hexdigest()
        self.enterContext(patch.dict(scan.ADVISORY_SCOPE, dict.fromkeys(scan.ADVISORY_SCOPE, digest)))
        self.fetch = self.enterContext(patch.object(scan, 'fetch_json', side_effect=self.source))
        self.log = self.enterContext(patch('builtins.print'))

    def source(self, url, token):
        self.assertEqual(token, '')
        if url == scan.WOLFI_FEED:
            return self.feed
        identifier = Path(url).stem
        return dict(cveMetadata=dict(cveId=identifier, state='PUBLISHED', dateUpdated='2026-12-24'),
                    containers=dict(cna=self.scope))

    def report(self):
        lines = []
        results = [('ok', *self.inventories[platform]) for platform in sbom.CPU]
        with patch.object(scan, 'download', return_value=(VERSION, SHA, IMAGE, self.distro)), \
                patch.object(scan, 'scan', side_effect=results):
            code = scan.run(self.root, self.root, '', lines)
        return code, '\n'.join(lines), json.loads((self.root / 'advisory-watch.json').read_text())

    def test_empty_grype_results_still_warn_on_all_relevant_platforms(self):
        code, report, evidence = self.report()
        self.assertEqual(code, 0)
        self.assertIn('::warning::', self.log.call_args.args[0])
        self.assertEqual(self.fetch.call_count, 4)
        self.assertEqual(report.count('CVE-2026-95619]'), 2)
        self.assertEqual(report.count('CVE-2026-102010]'), 2)
        self.assertEqual(report.count('CVE-2018-12440]'), 3)
        self.assertEqual(len(evidence['checks']), 7)
        for check in evidence['checks']:
            self.assertEqual(check['grype_matches'], [])
            if check['id'] in scan.GCC_ADVISORIES:
                self.assertTrue(check['platform'].startswith('linux-'))
                self.assertIn('upstream=gcc', check['inputs']['libstdc++']['purl'])
                self.assertEqual(check['inputs']['libgcc']['version'], '16.2.0-r5')
            else:
                self.assertEqual(check['inputs']['boringssl']['version'], scan.BORINGSSL_INPUTS[0])

    def test_debian_does_not_inherit_wolfi_coverage(self):
        self.distro = sbom.BOOKWORM
        code, report, evidence = self.report()
        self.assertEqual(code, 0)
        self.assertNotIn('CVE-2026-95619', report)
        self.assertNotIn('wolfi', evidence)
        self.assertEqual(len(evidence['checks']), 3)
        self.assertEqual(self.fetch.call_count, 1)

    def test_changes_to_either_apk_or_tls_source_require_review(self):
        items = self.inventories['linux-arm64'][0]
        for name in ('libgcc', 'libstdc++', 'boringssl'):
            with self.subTest(name=name), patch.dict(items[name], version='changed'):
                code, report, evidence = self.report()
                self.assertEqual(code, 2)
                self.assertIn(f'{name} `changed`', report)
                self.assertEqual({c['platform'] for c in evidence['checks'] if c['changes']}, {'linux-arm64'})
        for prop in self.inventories['macos-arm64'][0]['boringssl']['properties']:
            with self.subTest(prop=prop), patch.dict(prop, value='changed'):
                code, report, _ = self.report()
                self.assertEqual(code, 2)
                self.assertIn('BoringSSL inputs changed', report)

    def test_new_wolfi_fix_and_cna_change_require_review_without_grype_match(self):
        with patch.dict(self.fixes, {'16.2.0-r6': ['CVE-2026-95619 GHSA-alias']}):
            code, report, evidence = self.report()
            self.assertEqual(code, 2)
            self.assertEqual(report.count('Wolfi lists a fix'), 2)
            self.assertIn('16.2.0-r6', evidence['wolfi']['secfixes']['gcc'])
        self.scope['affected'][0]['product'] = 'changed'
        code, report, _ = self.report()
        self.assertEqual(code, 2)
        self.assertIn('CVE scope changed', report)

    def test_watched_matches_remain_subject_to_normal_grype_policy(self):
        components, matches = self.inventories['linux-amd64']
        for name, identifier in [('libgcc', 'CVE-2026-95619'), ('boringssl', 'CVE-2018-12440')]:
            match = finding('unknown', 'Critical')
            match['artifact'] = components[name]
            match['vulnerability']['id'] = identifier
            matches.append(match)
        code, report, evidence = self.report()
        self.assertEqual(code, 2)
        self.assertIn('2 High/Critical IDs', report)
        self.assertEqual([c['grype_matches'] for c in evidence['checks'] if c['grype_matches']], [['libgcc'], ['boringssl']])

    def test_related_id_needs_the_right_component_and_platform(self):
        items, matches = self.inventories['linux-arm64']
        for name in ('libstdc++', 'glibc-2.44'):
            match = finding('fixed', 'Medium')
            match.update(artifact=items[name], relatedVulnerabilities=[{'id': 'CVE-2026-102010'}])
            matches.append(match)
        code, _, evidence = self.report()
        self.assertEqual(code, 0)
        self.assertEqual([(c['platform'], c['grype_matches']) for c in evidence['checks'] if c['grype_matches']],
                         [('linux-arm64', ['libstdc++'])])

    def test_incomplete_sources_fail_and_keep_evidence(self):
        for problem in (dict(archs=['aarch64']), dict(packages=[]), dict(reponame='other')):
            with self.subTest(problem=problem), patch.dict(self.feed, problem), self.assertRaisesRegex(ValueError, 'Wolfi'):
                self.report()
        self.fetch.side_effect = [self.feed, scan.SourceError('network failure'),
                                  self.source('CVE-2026-95619.json', ''), {}]
        with self.assertRaisesRegex(ValueError, 'Incomplete advisory checks'):
            self.report()
        evidence = json.loads((self.root / 'advisory-watch.json').read_text())
        self.assertEqual(len(evidence['checks']), 7)
        self.assertTrue(all('CVE record unavailable' in c['changes'] for c in evidence['checks']))
        self.assertEqual(len(evidence['errors']), 3)
        self.assertIn('network failure', evidence['errors'][0])
        self.assertIn('Incomplete CVE record', evidence['errors'][1])


if __name__ == '__main__':
    unittest.main()
