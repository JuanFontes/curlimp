#!/usr/bin/env python3
"""Exercise the packaged CLI over real QUIC and test the TCP fallback on loopback."""
import asyncio
from functools import partial
import unittest

from aioquic.asyncio import QuicConnectionProtocol
from aioquic.asyncio.server import QuicServer
from aioquic.h3.connection import H3_ALPN, H3Connection
from aioquic.h3.events import HeadersReceived
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.events import HandshakeCompleted

import compat

# Curlimp 0.5.6 omits the QUIC transport parameters with these profiles.
# Keep both the strict failure and the fallback observable until they change.
TCP_FALLBACK_PROFILES = {'firefox133', 'firefox135', 'firefox144', 'tor145'}


class HTTP3Protocol(QuicConnectionProtocol):
    def __init__(self, quic, *, requests, **kwargs):
        super().__init__(quic, **kwargs)
        self.http = H3Connection(quic)
        self.requests = requests
        self.alpn = None

    def quic_event_received(self, event):
        if isinstance(event, HandshakeCompleted):
            self.alpn = event.alpn_protocol
        for message in self.http.handle_event(event):
            if isinstance(message, HeadersReceived):
                headers = dict(message.headers)
                self.requests.append((self.alpn, headers[b':method'], headers[b':path']))
                self.http.send_headers(message.stream_id, [
                    (b':status', b'200'),
                    (b'content-length', str(len(compat.BINARY)).encode()),
                ])
                self.http.send_data(message.stream_id, compat.BINARY, end_stream=True)


class DropUDP(asyncio.DatagramProtocol):
    """Simulate dropped QUIC traffic while HTTPS on the same port stays available."""
    received = False

    def datagram_received(self, data, addr):
        self.received = True


class HTTP3(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        compat.Compatibility.setUpClass()
        cls.addClassCleanup(compat.Compatibility.tearDownClass)
        cls.fixture = compat.Compatibility()

    async def start_quic(self):
        config = QuicConfiguration(is_client=False, alpn_protocols=H3_ALPN)
        config.load_cert_chain(self.fixture.cert, self.fixture.root / 'key.pem')
        self.requests = []
        factory = partial(HTTP3Protocol, requests=self.requests)
        _, server = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: QuicServer(configuration=config, create_protocol=factory),
            local_addr=self.fixture.tls.server_address)
        self.addCleanup(server.close)
        return self.fixture.tls_url + '/bytes'

    async def request(self, url, *options, trust=True, timeout=5):
        args = [*options, '--noproxy', '*', '--max-time', str(timeout)]
        if trust:
            args += ['--cacert', str(self.fixture.cert)]
        args += ['-w', '%{http_code}/%{http_version}', url]
        return await asyncio.to_thread(self.fixture.run_cli, args)

    async def assert_http3(self, url, *options):
        self.requests.clear()
        result = await self.request(url, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, compat.BINARY + b'200/3')
        self.assertEqual(self.requests, [('h3', b'GET', b'/bytes')])

    async def test_negotiation_and_binary_response(self):
        url = await self.start_quic()
        for flag in ('--http3-only', '--http3'):
            with self.subTest(flag=flag):
                await self.assert_http3(url, flag)

    async def test_catalog_negotiation(self):
        profiles = await asyncio.to_thread(self.fixture.run_cli, ['--list-profiles'])
        self.assertEqual(profiles.returncode, 0, profiles.stderr)
        names = profiles.stdout.decode().splitlines()
        self.assertTrue(TCP_FALLBACK_PROFILES < set(names))
        url = await self.start_quic()
        for name in names:
            with self.subTest(profile=name):
                options = ['--impersonate', name]
                if name not in TCP_FALLBACK_PROFILES:
                    await self.assert_http3(url, *options, '--http3-only')
                    continue
                self.requests.clear()
                with self.assertLogs('quic', level='WARNING') as logs:
                    strict = await self.request(url, *options, '--http3-only')
                    fallback = await self.request(url, *options, '--http3')
                self.assertIn('No QUIC transport parameters received', '\n'.join(logs.output))
                self.assertEqual(strict.returncode, 7, strict.stderr)
                self.assertEqual(strict.stdout, b'000/0')
                self.assertEqual(fallback.returncode, 0, fallback.stderr)
                self.assertEqual(fallback.stdout, compat.BINARY + b'200/1.1')
                self.assertEqual(self.requests, [])

    async def test_rejects_untrusted_certificate(self):
        result = await self.request(await self.start_quic(), '--http3-only', trust=False)
        self.assertEqual(result.returncode, 60, result.stderr)
        self.assertEqual(self.requests, [])

    async def test_fallback_policy(self):
        transport, sink = await asyncio.get_running_loop().create_datagram_endpoint(
            DropUDP, local_addr=self.fixture.tls.server_address)
        self.addCleanup(transport.close)
        url = self.fixture.tls_url + '/bytes'
        result = await self.request(url, '--http3')
        self.assertTrue(sink.received)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, compat.BINARY + b'200/1.1')
        sink.received = False
        strict = await self.request(url, '--http3-only', timeout=1)
        self.assertTrue(sink.received)
        self.assertEqual(strict.returncode, 28, strict.stderr)
        self.assertEqual(strict.stdout, b'000/0')


if __name__ == '__main__':
    unittest.main(verbosity=2)
