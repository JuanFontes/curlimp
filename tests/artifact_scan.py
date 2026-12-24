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


def bundle(path, prefix, cli=b'cli'):
    with tarfile.open(path, 'w:gz') as archive:
        for name, data in [('usr/local/bin/curlimp', cli), ('opt/native/runtime-packages.txt', PACKAGES.encode())]:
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

    def inventory(self, platform):
        stem = self.root / f'curlimp-{VERSION}-{platform}'
        archive = Path(f'{stem}.tar.gz')
        bundle(archive, stem.name + '/runtime/')
        app = sbom.component('bundle', 'curlimp', VERSION, properties=sbom.properties(
            platform=platform, revision=SHA, archive=archive.name),
            hashes=sbom.hashes(hashlib.sha256(archive.read_bytes()).hexdigest()))
        names = scan.NATIVE | {'libcurl-impersonate'}
        items = []
        if platform.startswith('linux-'):
            names.add('libidn2')
            items = sbom.runtime_packages(PACKAGES, 'amd64')
        items += [sbom.component(name, name, '1.0') for name in names]
        data = dict(bomFormat='CycloneDX', metadata={'component': app}, components=items)
        Path(f'{stem}.cdx.json').write_text(json.dumps(data))
        return archive, data

    def test_docker_files_links_and_debian_source_names(self):
        archive, data = self.inventory('linux-amd64')
        exported = archive.with_suffix('.docker.tar')
        bundle(exported, '')
        with patch.object(subprocess, 'run') as export:
            packages, count = scan.check_image(archive, IMAGE, 'linux-amd64')
            self.assertEqual(count, 3)
            export.assert_called_once_with(['crane', 'export', '--platform', 'linux/amd64', IMAGE, exported], check=True)
            bundle(exported, '', cli=b'changed')
            with self.assertRaisesRegex(ValueError, 'Docker files'):
                scan.check_image(archive, IMAGE, 'linux-amd64')
        with self.assertRaisesRegex(ValueError, 'Debian packages'):
            scan.prepare(data, archive, 'linux-amd64', VERSION, SHA, packages[:-1])
        items = scan.prepare(data, archive, 'linux-amd64', VERSION, SHA, packages)
        self.assertTrue(items['libc6']['purl'].endswith('arch=amd64&upstream=glibc'))
        self.assertTrue(items['libstdc++6']['purl'].endswith('arch=amd64&upstream=gcc-12'))
        self.assertIn(':facebook:zstandard:', items['zstd']['cpe'])
        self.assertIn(':tatsuhiro-t:ngtcp2:', items['ngtcp2']['cpe'])

    def test_macos_checks_both_archive_and_identity_before_scanning(self):
        archive, data = self.inventory('macos-arm64')
        with self.assertRaisesRegex(ValueError, 'identity'):
            scan.prepare(data, archive, 'macos-arm64', VERSION, '2' * 40, [])
        with self.assertRaisesRegex(ValueError, 'coverage'):
            scan.prepare({**data, 'components': []}, archive, 'macos-arm64', VERSION, SHA, [])
        archive.write_bytes(b'other')
        with patch.object(subprocess, 'check_output') as grype, self.assertRaisesRegex(ValueError, 'digest'):
            scan.scan(self.root, self.root, 'macos-arm64', VERSION, SHA, IMAGE)
        grype.assert_not_called()

    def test_invalid_database_and_scan_errors_fail_closed(self):
        self.inventory('macos-arm64')
        result = {'descriptor': {'db': {'status': {'valid': False}}, 'configuration': {'registry': 'private'}},
                  'matches': []}
        with patch.object(subprocess, 'check_output', side_effect=[json.dumps(result),
                                                                  subprocess.CalledProcessError(1, 'grype')]) as grype:
            for error in (ValueError, subprocess.CalledProcessError):
                with self.assertRaises(error):
                    scan.scan(self.root, self.root, 'macos-arm64', VERSION, SHA, IMAGE)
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
            with self.subTest(state=state, severity=severity), patch.object(scan, 'download', return_value=(VERSION, SHA, IMAGE)), \
                    patch.object(scan, 'scan', return_value=('ok', {'curl': {'version': '8.24.0'}},
                                                             [finding(state, severity)])) as grype, patch('builtins.print') as log:
                lines = []
                self.assertEqual(scan.run(self.root, self.root, '', lines), code)
                self.assertEqual(grype.call_count, 3)
                self.assertIn('CVE-2026-0001', '\n'.join(lines))
                self.assertIn('linux-amd64, linux-arm64, macos-arm64', '\n'.join(lines))
                if severity != 'Medium':
                    self.assertIn('::error::' if code else '::warning::', log.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
