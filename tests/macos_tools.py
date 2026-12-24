#!/usr/bin/env python3
"""Test the macOS CI setup with an isolated PATH and offline package managers."""
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/setup-macos-tools.sh'


class MacOSTools(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / 'bin'
        self.path = self.root / 'github-path'
        self.log = self.root / 'installed'
        self.path.touch()
        self.log.touch()
        self.mock('uname', 'if [ "$1" = -m ]; then echo arm64; else echo Darwin; fi')
        self.mock('cmake', 'echo "cmake version 3.20.0"')
        self.mock('ninja', 'echo 1.12.0')
        self.mock('go', 'echo "go version go1.26.1 darwin/arm64"')
        self.mock('nghttpd', 'echo --echo-upload')
        self.mock('openssl', 'echo "OpenSSL 3.5.0"')
        self.mock('cargo', 'echo "cargo 1.90.0 (test)"')
        self.mock('rustc', 'echo "rustc 1.90.0 (test)"')
        self.mock('rustup', '''
if [ "$1" = which ]; then
  [ "$2 $3" = "--toolchain 1.90.0" ] && [ -x "$PATH_BIN/$4" ]
else
  echo "rustup $*" >> "$LOG"
  /bin/cp "$ROOT/rust/cargo" "$PATH_BIN/"
fi''')
        self.mock('brew', '''
if [ "$1" = --prefix ]; then
  echo "$ROOT/opt/$2"
else
  echo "brew $*" >> "$LOG"
  shift
  for formula do /bin/cp -R "$ROOT/packages/$formula" "$ROOT/opt/"; done
fi''')
        (self.root / 'opt').mkdir()

    def mock(self, name, body, directory=None):
        path = (directory or self.bin) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
        path.chmod(0o755)

    def prepare(self, success=True):
        result = subprocess.run(['/bin/bash', str(SCRIPT)], text=True, capture_output=True,
                                env=dict(PATH=str(self.bin), PATH_BIN=str(self.bin),
                                         ROOT=str(self.root), LOG=str(self.log),
                                         GITHUB_PATH=str(self.path), RUSTUP_TOOLCHAIN='1.90.0'))
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return self.log.read_text().splitlines()

    def test_preinstalled_tools_need_no_installs(self):
        self.assertEqual(self.prepare(), [])
        self.assertEqual(self.path.read_text(), '')

    def test_keg_only_tools_are_exported_without_installing(self):
        self.mock('openssl', 'echo "LibreSSL 3.3.6"')
        (self.bin / 'nghttpd').unlink()
        http = self.root / 'opt/nghttp2/bin'
        tls = self.root / 'opt/openssl@3/bin'
        self.mock('nghttpd', 'echo --echo-upload', http)
        self.mock('openssl', 'echo "OpenSSL 3.5.0"', tls)
        self.assertEqual(self.prepare(), [])
        self.assertEqual(self.path.read_text().splitlines(), [str(http), str(tls)])

    def test_batch_only_missing_or_inadequate_tools(self):
        self.mock('cmake', 'echo "cmake version 3.19.9"')
        self.mock('cmake', 'echo "cmake version 4.2.0"', self.root / 'packages/cmake/bin')
        (self.bin / 'ninja').unlink()
        self.mock('ninja', 'echo 1.12.0', self.root / 'packages/ninja/bin')
        (self.root / 'rust').mkdir()
        (self.bin / 'cargo').rename(self.root / 'rust/cargo')
        self.assertEqual(self.prepare(), ['brew install cmake ninja',
                                          'rustup toolchain install 1.90.0 --profile minimal'])

    def test_broken_install_and_wrong_rust_version_fail(self):
        self.mock('rustc', 'echo "rustc 1.89.0 (test)"')
        self.assertEqual(self.prepare(success=False), [])
        self.mock('rustc', 'echo "rustc 1.90.0 (test)"')
        self.mock('nghttpd', 'echo "no upload support"')
        self.mock('nghttpd', 'exit 1', self.root / 'packages/nghttp2/bin')
        self.assertEqual(self.prepare(success=False), ['brew install nghttp2'])

    def test_reject_intel_before_install(self):
        self.mock('uname', 'if [ "$1" = -m ]; then echo x86_64; else echo Darwin; fi')
        self.assertEqual(self.prepare(success=False), [])


if __name__ == '__main__':
    unittest.main()
