#!/usr/bin/env python3
"""Exercise release signing policy without credentials or a public log entry."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release_signing as signing

SHA = '1' * 40
WORKFLOW = 'JuanFontes/curlimp/.github/workflows/release.yml@refs/heads/main'
EVENT = dict(GITHUB_WORKFLOW_REF=WORKFLOW, GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_SHA=SHA)


class SigningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / 'SHA256SUMS'
        self.bundle = self.root / 'SHA256SUMS.sigstore.json'
        self.files = [self.root / f'curlimp-{signing.release_version()}-{platform}.{suffix}'
                      for platform in ('linux-amd64', 'linux-arm64', 'macos-arm64')
                      for suffix in ('cdx.json', 'tar.gz')]
        for path in self.files:
            path.write_text(path.name)
        self.expected = ''.join(sorted(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n'
                                       for path in self.files))
        self.manifest.write_text(self.expected)

    def test_manual_main_only_and_verification_after_signing(self):
        self.manifest.write_text('original archive manifest')

        def cosign(args, *, cwd, check):
            self.assertTrue(check)
            self.assertEqual(cwd, self.root)
            self.assertEqual(self.manifest.read_text(), self.expected)
            if args[1] == 'sign-blob':
                self.assertEqual(args, ['cosign', 'sign-blob', '--yes', '--oidc-provider', 'github-actions',
                                        '--bundle', self.bundle.name, self.manifest.name])
                self.bundle.write_bytes(b'signature')
            else:
                self.assertEqual(args, ['cosign', 'verify-blob', '--bundle', self.bundle.name,
                                        '--certificate-identity', 'https://github.com/' + WORKFLOW,
                                        '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com',
                                        '--certificate-github-workflow-sha', SHA, self.manifest.name])

        with patch.dict(os.environ, EVENT), patch.object(signing.release_sbom, 'generate') as generate, \
                patch.object(subprocess, 'run', side_effect=cosign) as run:
            signing.sign(self.root, SHA)
            generate.assert_called_once_with(self.root, SHA)
            self.assertEqual(run.call_count, 2)

    def test_untrusted_context_cannot_sign(self):
        with patch.object(subprocess, 'run') as run, patch.object(signing.release_sbom, 'generate') as generate:
            for key, value in [('GITHUB_WORKFLOW_REF', WORKFLOW.replace('main', 'dev')),
                               ('GITHUB_WORKFLOW_REF', WORKFLOW.replace('JuanFontes', 'fork')),
                               ('GITHUB_SHA', '2' * 40), ('GITHUB_EVENT_NAME', 'pull_request')]:
                with self.subTest(key=key), patch.dict(os.environ, {**EVENT, key: value}), \
                        self.assertRaises(ValueError):
                    signing.sign(self.root, SHA)
            run.assert_not_called()
            generate.assert_not_called()

    def test_rejects_tampering_or_unlisted_files_before_invoking_cosign(self):
        self.bundle.write_bytes(b'signature')
        with patch.object(subprocess, 'run') as run:
            for path in [*self.files, self.manifest]:
                with self.subTest(path=path):
                    data = path.read_bytes()
                    path.write_bytes(data + b'x')
                    with self.assertRaises(ValueError):
                        signing.verify(self.root, SHA)
                    path.write_bytes(data)
            extra = self.root / 'extra'
            extra.write_bytes(b'extra')
            with self.assertRaises(ValueError):
                signing.verify(self.root, SHA)
            extra.unlink()
            self.bundle.unlink()
            with self.assertRaises(ValueError):
                signing.verify(self.root, SHA)
            self.bundle.symlink_to(self.manifest)
            with self.assertRaises(ValueError):
                signing.verify(self.root, SHA)
            run.assert_not_called()

    def test_failed_signature_verification_propagates(self):
        self.bundle.write_bytes(b'wrong signature')
        with patch.object(subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'cosign')), \
                self.assertRaises(subprocess.CalledProcessError):
            signing.verify(self.root, SHA)


if __name__ == '__main__':
    unittest.main()
