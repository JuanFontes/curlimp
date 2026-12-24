#!/usr/bin/env python3
"""Exercise Linux IDN handling through a loopback proxy without external DNS."""
import http.server
import os
import subprocess
import threading
import unittest


class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get('Host')))
        self.send_response(204)
        self.end_headers()


class LinuxIdn(unittest.TestCase):
    def test_utf8_hosts_in_the_c_locale(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
        server.requests = []
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        # U+2EBF0 became valid in Unicode 15.1. U+0378 is unassigned in both
        # the default and transitional IDNA modes used by libcurl.
        cases = [('xn--bcher-kva', 'xn--bcher-kva'), ('bücher', 'xn--bcher-kva'),
                 ('e\u0301', 'xn--9ca'), ('faß', 'xn--fa-hia'),
                 ('\U0002ebf0', 'xn--8g0n'), ('\u0378', None)]
        for label, ascii_label in cases:
            with self.subTest(label=label):
                server.requests.clear()
                result = subprocess.run(
                    [os.environ['CLI'], '-sS', '--proxy', f'http://127.0.0.1:{server.server_port}',
                     '--noproxy', '', '--max-time', '3', f'http://{label}.example/check'],
                    capture_output=True, timeout=5, env=dict(os.environ, LC_ALL='C'))
                if ascii_label is None:
                    self.assertEqual(result.returncode, 3, result.stderr)
                    self.assertEqual(server.requests, [])
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    host = f'{ascii_label}.example'
                    self.assertEqual(server.requests, [(f'http://{host}/check', host)])


if __name__ == '__main__':
    unittest.main(verbosity=2)
