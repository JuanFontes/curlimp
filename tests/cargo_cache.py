#!/usr/bin/env python3
"""Check macOS Cargo cache isolation and integrity without a native engine."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import cargo_cache as cache


class CargoCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / 'repo'
        self.workspace = Path(tmp.name) / 'cargo'
        self.files = ['Cargo.toml', 'Cargo.lock', 'build.rs', 'src/main.rs', 'src/help.txt',
                      'src/profiles.txt', 'native/bridge.c', 'tests/cli.rs', 'completions/_curlimp']
        for name in self.files:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)

    def key(self, native='engine', rust='rust'):
        return cache.key(self.repo, {'native': native, 'rust': rust})

    def test_key_includes_all_compiled_inputs_but_ignores_unrelated_files(self):
        original = self.key()
        self.assertNotEqual(original, self.key(native='other'))
        self.assertNotEqual(original, self.key(rust='other'))
        (self.repo / 'tests/compat.py').write_text('different test')
        self.assertEqual(original, self.key())
        for name in self.files:
            with self.subTest(name=name):
                path = self.repo / name
                path.write_text('different content')
                self.assertNotEqual(original, self.key())
                path.write_text(name)

    def test_prepare_validates_staged_inputs_even_with_a_matching_manifest(self):
        identity = {'native': 'engine', 'rust': 'rust'}
        cache.prepare(self.repo, self.workspace, identity)
        binary = self.workspace / 'target/release/curlimp'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'compiled')
        cache.seal(self.workspace, self.key())
        cache.prepare(self.repo, self.workspace, identity)
        self.assertTrue(binary.is_file())
        extra = self.workspace / 'source/build-extra.rs'
        extra.write_text('unexpected')
        cache.seal(self.workspace, self.key())
        cache.prepare(self.repo, self.workspace, identity)
        self.assertFalse(extra.exists())
        self.assertFalse(binary.exists())
        (self.repo / 'src/main.rs').write_text('new revision')
        cache.prepare(self.repo, self.workspace, identity)
        self.assertEqual((self.workspace / 'source/src/main.rs').read_text(), 'new revision')

    def test_verified_restore_keeps_source_times_and_rejects_bad_targets(self):
        key = self.key()
        cache.stage(self.repo, self.workspace)
        binary = self.workspace / 'target/release/curlimp'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'compiled')
        cache.seal(self.workspace, key)
        source = self.workspace / 'source/src/main.rs'
        before = source.stat().st_mtime_ns
        (self.repo / 'src/main.rs').touch()
        cache.verify(self.workspace, self.key())
        self.assertEqual(source.stat().st_mtime_ns, before)
        for path in [source, binary, self.workspace / 'target/extra']:
            with self.subTest(path=path):
                previous = path.read_bytes() if path.exists() else None
                path.write_bytes(b'corrupt')
                with self.assertRaises(ValueError):
                    cache.verify(self.workspace, key)
                if previous is not None:
                    path.write_bytes(previous)
                else:
                    path.unlink()
        with self.assertRaises(ValueError):
            cache.verify(self.workspace, self.key(native='new'))
        binary.unlink()
        with self.assertRaises(ValueError):
            cache.seal(self.workspace, key)


if __name__ == '__main__':
    unittest.main()
