#!/usr/bin/env python3
"""Compare the packaged CLI with Curlimp's own TLS and HTTP/2 baseline on loopback."""
from concurrent.futures import ThreadPoolExecutor
import socket
import ssl
import struct
import unittest

import compat

# Observed with Curlimp 0.5.5. Each row groups profiles with the same ordered
# SETTINGS, connection WINDOW_UPDATE increment and initial HEADERS priority.
# Priority is (exclusive, weight) relative to stream 0, or None when absent.
# These are regression expectations, not captures from third-party browsers.
BASELINES = (
    ('chrome99 chrome99_android chrome100 chrome101 chrome104 edge99 edge101',
     [(1, 65536), (3, 1000), (4, 6291456), (6, 262144)], 15663105, (True, 256)),
    ('chrome107 chrome110 chrome116',
     [(1, 65536), (2, 0), (3, 1000), (4, 6291456), (6, 262144)], 15663105, (True, 256)),
    ('chrome119 chrome120 chrome123 chrome124 chrome131 chrome131_android '
     'chrome133a chrome136 chrome142 chrome145 chrome146 chrome150',
     [(1, 65536), (2, 0), (4, 6291456), (6, 262144)], 15663105, (True, 256)),
    ('firefox133 firefox135',
     [(1, 65536), (2, 0), (4, 131072), (5, 16384)], 12517377, (False, 256)),
    ('firefox144 firefox147 tor145',
     [(1, 65536), (2, 0), (4, 131072), (5, 16384)], 12517377, (False, 42)),
    ('safari153 safari155', [(4, 4194304), (3, 100)], 10485760, (False, 255)),
    ('safari170', [(2, 0), (4, 4194304), (3, 100)], 10485760, (False, 255)),
    ('safari172_ios', [(2, 0), (4, 2097152), (3, 100)], 10485760, (False, 255)),
    ('safari180 safari180_ios', [(2, 0), (3, 100), (4, 2097152), (8, 1), (9, 1)], 10420225, (False, 256)),
    ('safari184 safari184_ios', [(2, 0), (3, 100), (4, 2097152), (9, 1)], 10420225, (False, 256)),
    ('safari260 safari2601 safari260_ios', [(2, 0), (3, 100), (4, 2097152), (9, 1)], 10420225, None),
)


def read_frame(reader):
    # RFC 9113 sections 4 and 6. The server never advertises a larger frame size.
    header = reader.read(9)
    if len(header) != 9:
        raise AssertionError('Incomplete HTTP/2 frame header')
    size, kind, flags, stream = struct.unpack('!3sBBI', header)
    length = int.from_bytes(size, 'big')
    if length > 16384:
        raise AssertionError(f'Oversized HTTP/2 frame of {length} bytes')
    data = reader.read(length)
    if len(data) != length:
        raise AssertionError('Incomplete HTTP/2 frame payload')
    return kind, flags, stream, data


class ProfileProtocols(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compat.Compatibility.setUpClass()
        cls.addClassCleanup(compat.Compatibility.tearDownClass)
        cls.fixture = compat.Compatibility()

    def http2(self, tls, reader):
        self.assertEqual(reader.read(24), b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n')
        tls.sendall(b'\x00\x00\x00\x04\x00\x00\x00\x00\x00')  # Empty server SETTINGS
        kind, flags, stream, data = read_frame(reader)
        self.assertEqual((kind, flags, stream), (4, 0, 0), 'Expected initial SETTINGS')
        settings = list(struct.iter_unpack('!HI', data))
        tls.sendall(b'\x00\x00\x00\x04\x01\x00\x00\x00\x00')  # SETTINGS ACK
        window = priority = None
        # The peer can acknowledge our SETTINGS before or after its request.
        for _ in range(3):
            kind, flags, stream, data = read_frame(reader)
            if kind == 4:
                self.assertEqual((flags, stream, data), (1, 0, b''))
            elif kind == 8:
                self.assertIsNone(window)
                self.assertEqual((flags, stream), (0, 0))
                window, = struct.unpack('!I', data)
            else:
                self.assertEqual((kind, stream), (1, 1), 'Expected request HEADERS on stream 1')
                self.assertIn(flags, (0x05, 0x25))  # END_STREAM | END_HEADERS, optional PRIORITY
                if flags & 0x20:
                    dependency, weight = struct.unpack('!IB', data[:5])
                    self.assertEqual(dependency & 0x7fffffff, 0)
                    priority = (bool(dependency >> 31), weight + 1)
                # HEADERS on stream 1, END_STREAM | END_HEADERS, HPACK static index 8 (200).
                tls.sendall(b'\x00\x00\x01\x01\x05\x00\x00\x00\x01\x88')
                return settings, window, priority
        self.fail('Missing HTTP/2 request HEADERS')

    def observe(self, *flags, protocols=('h2', 'http/1.1'), version=ssl.TLSVersion.TLSv1_3, expected='h2'):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.fixture.cert, self.fixture.root / 'key.pem')
        context.maximum_version = version
        context.set_alpn_protocols(protocols)
        with ThreadPoolExecutor(max_workers=1) as pool, socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            server.settimeout(5)
            url = f'https://127.0.0.1:{server.getsockname()[1]}/'
            args = [*flags, '--cacert', str(self.fixture.cert), '-w', '%{http_code}/%{http_version}', url]
            client = pool.submit(self.fixture.run_cli, args)
            raw, _ = server.accept()
            raw.settimeout(5)
            with context.wrap_socket(raw, server_side=True) as tls, tls.makefile('rb') as reader:
                self.assertEqual(tls.version(), 'TLSv1.3' if version == ssl.TLSVersion.TLSv1_3 else 'TLSv1.2')
                self.assertEqual(tls.selected_alpn_protocol(), expected)
                if expected == 'h2':
                    observed = self.http2(tls, reader)
                else:
                    observed = None
                    self.assertEqual(reader.readline(1024), b'GET / HTTP/1.1\r\n')
                    for _ in range(64):
                        if reader.readline(8192) == b'\r\n':
                            break
                    else:
                        self.fail('Incomplete HTTP/1.1 request headers')
                    tls.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                result = client.result()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b'200/2' if expected == 'h2' else b'200/1.1')
                return observed

    def test_catalog_negotiation(self):
        profiles = self.fixture.run_cli(['--list-profiles'])
        self.assertEqual(profiles.returncode, 0, profiles.stderr)
        self.assertCountEqual(profiles.stdout.decode().splitlines(),
                              [name for names, *_ in BASELINES for name in names.split()])
        for names, settings, window, priority in BASELINES:
            for name in names.split():
                with self.subTest(profile=name):
                    self.assertEqual(self.observe('--impersonate', name), (settings, window, priority))

    def test_default_negotiation(self):
        default = next((settings, window, priority) for names, settings, window, priority in BASELINES
                       if 'chrome150' in names.split())
        self.assertEqual(self.observe(), default)

    def test_tls12_negotiates_http2(self):
        self.observe(version=ssl.TLSVersion.TLSv1_2)

    def test_server_only_offers_http11(self):
        self.observe(protocols=('http/1.1',), expected='http/1.1')

    def test_explicit_http11_on_dual_protocol_server(self):
        self.observe('--http1.1', expected='http/1.1')


if __name__ == '__main__':
    unittest.main(verbosity=2)
