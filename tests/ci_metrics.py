#!/usr/bin/env python3
"""Exercise cache reporting offline without running Docker or GitHub Actions."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ci_metrics as metrics


ENGINE = '[native-builder 8/8] RUN sh scripts/build-engine.sh /build /opt/native "2" && rm -rf /build'
CLI = '[linux/arm64 builder 8/9] RUN cargo build --release --locked'


def vertex(name, **fields):
    return json.dumps({'vertexes': [dict(name=name, **fields)]}).encode() + b'\n'


class RuntimeMetrics(unittest.TestCase):
    def test_interleaved_raw_progress_and_omitted_cache_flag(self):
        events = [vertex(ENGINE, started='t1'), vertex(CLI, started='t2'),
                  b'{"logs":[{"data":"untrusted output"}]}', b'invalid json',
                  vertex(CLI, completed='t3'), vertex(ENGINE, completed='t4', cached=True)]
        self.assertEqual(metrics.layer_states(events), ('cached', 'built'))

    def test_partial_failed_skipped_and_conflicting_records_are_unknown(self):
        events = [vertex(ENGINE, cached=True), vertex(ENGINE, completed='t1', error='failed'),
                  vertex(ENGINE, completed='t2', skipped=True, cached=True),
                  vertex(CLI, completed='t3', cached=True), vertex(CLI, completed='t4', cached=False)]
        self.assertEqual(metrics.layer_states(events), ('unknown', 'unknown'))

    def test_buildx_unavailable_or_ambiguous(self):
        with patch.object(metrics.subprocess, 'run') as run:
            for ref in ('', 'some-ref', 'other/node/id', 'build/node/--help'):
                self.assertEqual(metrics.buildx_layers('build', ref), ('unknown', 'unknown'))
            run.assert_not_called()
            for error in [OSError(), subprocess.TimeoutExpired('docker', 5),
                          subprocess.CalledProcessError(1, 'docker')]:
                run.side_effect = error
                self.assertEqual(metrics.buildx_layers('build', 'build/node/id'), ('unknown', 'unknown'))

    def summary(self, *args, started='123'):
        argv = ['ci_metrics.py', '--result', 'success', '--started', started, *args]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'summary'
            path.write_text('Previous result\n')
            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(path)), patch.object(sys, 'argv', argv), \
                    patch.object(metrics.time, 'time', return_value=154), contextlib.redirect_stdout(io.StringIO()) as log:
                metrics.main()
            self.assertEqual(path.read_text(), 'Previous result\n' + log.getvalue())
            return log.getvalue()

    def test_exact_record_only_and_no_log_data_in_summary(self):
        def docker(command, **kwargs):
            self.assertEqual(command, ['docker', 'buildx', 'history', 'logs', '--builder',
                                       'build', '--progress=rawjson', 'record'])
            self.assertEqual(kwargs['stderr'], subprocess.STDOUT)
            kwargs['stdout'].write(b'private log text\n' + vertex(CLI, completed='t1', cached=True))
        with patch.object(metrics.subprocess, 'run', side_effect=docker):
            result = self.summary('--platform', 'linux/amd64', '--builder', 'build',
                                  '--build-ref', 'build/node/record')
        self.assertIn('| success | 31s | unknown | cached |', result)
        self.assertNotIn('private', result)

    def test_macos_measures_the_cli_artifact_and_rejects_ambiguous_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'build.jsonl'
            for fresh, expected in [(True, 'cached'), (False, 'built'), (None, 'unknown')]:
                event = dict(reason='compiler-artifact', target=dict(name='curlimp', kind=['bin']), fresh=fresh)
                log = json.dumps(dict(event, target=dict(name='curlimp', kind=['lib']))) + '\n'
                path.write_text(log + json.dumps(event) + '\n')
                result = self.summary('--platform', 'macos/arm64', '--native-cache', 'verified',
                                      '--cargo-log', str(path))
                self.assertIn(f'| verified | {expected} |', result)
            for content in ['invalid', log, (json.dumps(dict(event, fresh=True)) + '\n') * 2]:
                path.write_text(content)
                self.assertEqual(metrics.cargo_state(path), 'unknown')

    def test_macos_verification_and_distribution_need_no_docker_history(self):
        with patch.object(metrics, 'buildx_layers') as history:
            for state in ['verified', 'rebuilt', '']:
                result = self.summary('--platform', 'macos/arm64', '--native-cache', state)
                self.assertIn(f"| {state or 'unknown'} | unknown |", result)
            result = self.summary('--platform', 'linux/X64', '--distribution', started='')
            self.assertIn('linux/amd64', result)
            self.assertIn('| unknown | no compilation | no compilation |', result)
            history.assert_not_called()


if __name__ == '__main__':
    unittest.main()
