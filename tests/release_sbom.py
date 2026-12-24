#!/usr/bin/env python3
"""Exercise offline CycloneDX generation with the checkout's real source pins."""
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/release_sbom.py'
VERSION = subprocess.check_output([sys.executable, str(SCRIPT.with_name('release_version.py'))], text=True).strip()
REVISION = 'a' * 40
LOCK = dict(re.findall(r'^(\w+)=(.+)$', (ROOT / 'engine.lock').read_text(), re.M))
VENDOR = ROOT / 'vendor/engine'
INPUTS = (VENDOR / 'SHA256SUMS').read_text()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def properties(component):
    return {entry['name']: entry['value'] for entry in component['properties']}


class ReleaseSbomTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / 'SHA256SUMS'
        self.bundle('linux-amd64')
        self.bundle('linux-arm64')
        self.bundle('macos-arm64')

    def bundle(self, platform, *, revision=REVISION, override=None, link=None):
        name = f'curlimp-{VERSION}-{platform}'
        system, arch = platform.split('-')
        linux = system == 'linux'
        cpu = {'amd64': 'x86_64', 'arm64': 'aarch64'}[arch] if linux else 'arm64'
        prefix = 'runtime/opt/native/' if linux else 'provenance/'
        fields = ['ENGINE_VERSION', 'ENGINE_REVISION', 'ENGINE_VENDOR_SHA256']
        if linux:
            fields.extend(['LIBIDN2_VERSION', 'LIBIDN2_SOURCE_SHA256'])
        lines = ['build_kind=source', 'engine_source=vendored', f'architecture={cpu}']
        if not linux:
            lines.extend(['platform=macos', 'idn_backend=AppleIDN'])
        lines.extend(f'{key.lower()}={LOCK[key]}' for key in fields)
        lines.extend(line for line in (VENDOR / 'CMakeLists.txt').read_text().splitlines()
                     if line.startswith('set(') and re.search('_(VERSION|COMMIT|URL_HASH) ', line))
        lines.extend(line for line in INPUTS.splitlines() if '  patches/' in line)
        files = {
            'release.json': json.dumps(dict(version=VERSION, system=system, architecture=arch, source_revision=revision)),
            'runtime/usr/local/bin/curlimp' if linux else 'curlimp': 'executable',
            'runtime/opt/native/lib/libcurl-impersonate.so.4' if linux else 'lib/libcurl-impersonate.4.dylib': 'engine',
            prefix + 'engine-build.txt': '\n'.join(lines),
            prefix + 'engine-inputs.sha256': INPUTS,
        }
        if linux:
            files[prefix + 'runtime-packages.txt'] = (
                f'ca-certificates 20250419~deb12u2\ngcc-12-base 12.2\nlibc6:{arch} 2.36\n'
                f'libgcc-s1:{arch} 12.2\nlibstdc++6:{arch} 12.2+deb12u1\n')
        if override:
            path, old, new = override
            self.assertIn(old, files[prefix + path])
            files[prefix + path] = files[prefix + path].replace(old, new, 1)
        with tarfile.open(self.root / f'{name}.tar.gz', 'w:gz') as tar:
            for path, content in files.items():
                item = tarfile.TarInfo(f'{name}/{path}')
                if path == link:
                    item.type = tarfile.SYMTYPE
                    item.linkname = '/etc/passwd'
                    tar.addfile(item)
                else:
                    data = content.encode()
                    item.size = len(data)
                    tar.addfile(item, io.BytesIO(data))
        self.manifest.write_text(''.join(sorted(f'{sha(p.read_bytes())}  {p.name}\n'
                                                for p in self.root.glob('*.tar.gz'))))

    def generate(self, error=None):
        result = subprocess.run([sys.executable, str(SCRIPT), '--release-dir', str(self.root),
                                 '--revision', REVISION], capture_output=True, text=True)
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)

    def test_inventories_match_platform_pins_and_archive_bytes(self):
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        self.generate()
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(len(list(self.root.glob('*.cdx.json'))), 3)
        for platform in ('linux-amd64', 'linux-arm64', 'macos-arm64'):
            with self.subTest(platform=platform):
                name = f'curlimp-{VERSION}-{platform}'
                bom = json.loads((self.root / f'{name}.cdx.json').read_text())
                self.assertEqual((bom['bomFormat'], bom['specVersion']), ('CycloneDX', '1.6'))
                app = bom['metadata']['component']
                self.assertEqual(app['hashes'], [{'alg': 'SHA-256', 'content': sha(before[self.root / f'{name}.tar.gz'])}])
                self.assertEqual(properties(app)['curlimp:revision'], REVISION)
                self.assertEqual(properties(app)['curlimp:executable_sha256'], sha(b'executable'))
                components = {item['name']: item for item in bom['components']}
                refs = {item['bom-ref'] for item in bom['components']}
                self.assertEqual(len(refs), len(bom['components']))
                self.assertEqual(refs, {ref for edge in bom['dependencies'] for ref in edge['dependsOn']})
                engine = components['libcurl-impersonate']
                self.assertEqual(engine['hashes'][0]['content'], sha(b'engine'))
                curl = components['curl']
                self.assertEqual(properties(curl)['curlimp:patch_sha256'], sha((VENDOR / 'patches/curl.patch').read_bytes()))
                self.assertIn(properties(curl)['curlimp:source_archive_sha256'], (VENDOR / 'CMakeLists.txt').read_text())
                self.assertRegex(curl['version'], r'^\d+\.\d+\.\d+$')
                if platform == 'macos-arm64':
                    self.assertEqual(properties(engine)['curlimp:idn_backend'], 'AppleIDN')
                    self.assertNotIn('libidn2', components)
                    self.assertFalse(any(ref.startswith('deb:') for ref in refs))
                else:
                    self.assertEqual(components['libidn2']['version'], LOCK['LIBIDN2_VERSION'])
                    self.assertTrue(components['ca-certificates']['purl'].endswith('?arch=all'))
                    self.assertTrue(components['gcc-12-base']['purl'].endswith('?arch=' + platform.split('-')[1]))
                    self.assertEqual(components['libc6']['version'], '2.36')
                    self.assertEqual(components['libstdc++6']['purl'],
                                     'pkg:deb/debian/libstdc%2B%2B6@12.2%2Bdeb12u1?arch=' + platform.split('-')[1])

    def test_bad_manifest_or_revision_leaves_no_documents(self):
        self.manifest.write_text(self.manifest.read_text() + self.manifest.read_text())
        self.generate('SHA256SUMS')
        self.bundle('macos-arm64', revision='b' * 40)
        self.generate('metadata')
        self.assertFalse(list(self.root.glob('*.cdx.json')))

    def test_rejects_mismatched_engine_and_debian_inputs_even_when_archives_match_manifest(self):
        for override, error in [
                (('engine-inputs.sha256', 'patches/curl.patch', 'patches/other.patch'), 'manifest'),
                (('engine-build.txt', 'SHA256=', 'SHA256=a'), 'Native sources'),
                (('engine-build.txt', 'patches/curl.patch', 'patches/other.patch'), 'patches'),
                (('runtime-packages.txt', 'libc6:arm64', 'libc6:amd64'), 'package'),
                (('runtime-packages.txt', 'libc6:arm64 2.36\n', ''), 'Incomplete')]:
            with self.subTest(override=override):
                self.bundle('linux-arm64', override=override)
                self.generate(error)
                self.assertFalse(list(self.root.glob('*.cdx.json')))

    def test_refuses_symlinked_provenance_and_existing_output(self):
        self.bundle('macos-arm64', link='provenance/engine-build.txt')
        self.generate('regular file')
        self.bundle('macos-arm64')
        existing = self.root / f'curlimp-{VERSION}-macos-arm64.cdx.json'
        existing.write_text('original')
        self.generate('overwrite')
        self.assertEqual(list(self.root.glob('*.cdx.json')), [existing])
        self.assertEqual(existing.read_text(), 'original')


if __name__ == '__main__':
    unittest.main()
