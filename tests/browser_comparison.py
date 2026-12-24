#!/usr/bin/env python3
"""Compare cold, local browser and Curlimp requests in the isolated test image."""
import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import queue
import re
import signal
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import time

import dpkt
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import RemoteSettingsChanged, RequestReceived, WindowUpdated

PAGE = b'<!doctype html><link rel="icon" href="data:,"><title>loopback</title>ok'
CLI = '/client/curlimp'
BROWSERS = {
    'chrome': ('/browsers/chrome-linux64/chrome', r'Google Chrome for Testing (\d+)\.'),
    'firefox': ('/browsers/firefox/firefox', r'Mozilla Firefox (\d+)\.'),
}


def without_grease(values):
    # RFC 8701 reserves 0x0a0a, 0x1a1a, ..., 0xfafa.
    return tuple(v for v in values if v not in range(0x0a0a, 0x10000, 0x1010))


def hello_fields(data):
    hello = dpkt.ssl.TLSClientHello(data[4:])
    extensions = dict(hello.extensions)

    def vector(code, prefix=2):
        raw = extensions[code]
        if int.from_bytes(raw[:prefix], 'big') != len(raw) - prefix:
            raise ValueError('Invalid extension length')
        return without_grease(v for v, in struct.iter_unpack('!H', raw[prefix:]))

    order = without_grease(code for code, _ in hello.extensions)
    return {
        'cipher_suites': without_grease(s.code for s in hello.ciphersuites),
        'extension_set': frozenset(order),
        'extension_order': order,
        'versions': vector(43, 1),
        'groups': vector(10),
        'signature_algorithms': vector(13),
        'offered_alpn': extensions[16],
    }


def read_request(tls):
    if (tls.version(), tls.selected_alpn_protocol()) != ('TLSv1.3', 'h2'):
        raise ValueError('Expected TLS 1.3 and HTTP/2')
    conn = H2Connection(H2Configuration(client_side=False, normalize_inbound_headers=False))
    conn.initiate_connection()
    tls.sendall(conn.data_to_send())
    settings, windows = [], []
    while data := tls.recv(16384):
        for event in conn.receive_data(data):
            if isinstance(event, RemoteSettingsChanged):
                settings.extend((int(k), v.new_value) for k, v in event.changed_settings.items())
            if isinstance(event, WindowUpdated) and event.stream_id == 0:
                windows.append(event.delta)
            if isinstance(event, RequestReceived):
                headers = dict(event.headers)
                if not settings or headers[b':path'] != b'/' or headers[b':method'] != b'GET':
                    raise ValueError('Invalid first request')
                p = event.priority_updated
                names = [k for k, _ in event.headers if not k.startswith(b':')]
                conn.send_headers(event.stream_id, [(b':status', b'200'), (b'content-type', b'text/html')])
                conn.send_data(event.stream_id, PAGE, end_stream=True)
                tls.sendall(conn.data_to_send())
                return {
                    'negotiation': (tls.version(), tls.selected_alpn_protocol()),
                    'settings': settings,
                    'connection_window': windows,
                    'request_priority': (p.depends_on, p.weight, p.exclusive) if p else None,
                    'pseudo_header_order': [k for k, _ in event.headers if k.startswith(b':')],
                    'header_name_set': frozenset(names),
                    'header_name_sequence': names,
                }
        tls.sendall(conn.data_to_send())
    raise EOFError('No request')


class Capture(socketserver.BaseRequestHandler):
    def handle(self):
        # Some browsers speculatively open more than one connection. Associate
        # the complete ClientHello with the socket carrying the navigation.
        hellos = []

        def on_message(conn, direction, version, content_type, msg_type, data):
            if direction == 'read' and content_type == 22 and msg_type == 1:
                hellos.append(data)

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain('server.pem', 'server.key')
        context.set_alpn_protocols(['h2', 'http/1.1'])
        # CPython's OpenSSL callback reassembles handshakes across TLS records.
        context._msg_callback = on_message
        self.request.settimeout(10)
        try:
            with context.wrap_socket(self.request, server_side=True) as tls:
                request = read_request(tls)
                hello, = hellos
                self.server.results.put(hello_fields(hello) | request)
        except (OSError, EOFError) as error:
            self.server.errors.append(str(error))
        except Exception as error:
            self.server.results.put(error)


def certificate():
    def openssl(*args):
        subprocess.run(['openssl', *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
            '-subj', '/CN=Loopback CA', '-keyout', 'ca.key', '-out', 'ca.pem')
    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
            '-keyout', 'server.key', '-out', 'server.csr')
    Path('ext').write_text('subjectAltName=DNS:localhost\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n')
    openssl('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
            '-CAcreateserial', '-days', '1', '-extfile', 'ext', '-out', 'server.pem')


def browser_command(name, home):
    profile = home / 'profile'
    profile.mkdir()
    db = profile if name == 'firefox' else home / '.pki/nssdb'
    db.mkdir(parents=True, exist_ok=True)
    certutil = ['certutil', '-d', f'sql:{db}']
    subprocess.run([*certutil, '-N', '--empty-password'], check=True)
    subprocess.run([*certutil, '-A', '-n', 'loopback', '-t', 'C,,', '-i', 'ca.pem'], check=True)
    exe = BROWSERS[name][0]
    if name == 'firefox':
        return [exe, '--no-remote', '--headless', '--profile', str(profile)]
    # This fixture runs only as a non-root user in an offline, disposable container.
    return [exe, '--headless', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
            '--no-first-run', '--no-default-browser-check', '--disable-component-update',
            '--disable-sync', f'--user-data-dir={profile}']


def capture(server, name, profile):
    url = f'https://localhost:{server.server_address[1]}/'
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        env = {'HOME': str(home), 'PATH': os.defpath, 'LANG': 'C.UTF-8'}
        if not name:
            result = subprocess.run([CLI, '-q', '-fsS', '--noproxy', '*', '--cacert', 'ca.pem',
                                     '--impersonate', profile, url], env=env, timeout=10,
                                    stdout=subprocess.PIPE, check=True)
            if result.stdout != PAGE:
                raise ValueError('Unexpected CLI response')
        else:
            process = subprocess.Popen([*browser_command(name, home), url], env=env, start_new_session=True)
            try:
                deadline = time.monotonic() + 30
                while server.results.empty() and time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    time.sleep(0.1)
            finally:
                # End this dedicated process group after the first request.
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        try:
            result = server.results.get(timeout=1)
        except queue.Empty:
            raise RuntimeError(f'No navigation from {name or profile}: {server.errors}') from None
        if isinstance(result, Exception):
            raise result
        return result


def sample(name, profile):
    with socketserver.ThreadingTCPServer(('127.0.0.1', 0), Capture) as server:
        server.daemon_threads = True
        server.results = queue.Queue()
        server.errors = []
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            return capture(server, name, profile)
        finally:
            server.shutdown()
            thread.join()


def compare(browser, cli):
    if any(v != browser[0] for v in browser):
        return 'both vary' if any(v != cli[0] for v in cli) else 'browser varies'
    if any(v != cli[0] for v in cli):
        return 'client varies'
    return 'match' if browser[0] == cli[0] else 'different'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('browser', choices=BROWSERS)
    args = parser.parse_args()
    if not Path('/.dockerenv').exists() or os.getuid() == 0:
        parser.error('Use the non-root Docker fixture with --network none')
    # Linux may expose unused tunnel interfaces even under --network none.
    if any(name != 'lo' and int(Path('/sys/class/net', name, 'flags').read_text(), 16) & 1
           for _, name in socket.if_nameindex()):
        parser.error('External network interface is up. Use --network none')
    exe, pattern = BROWSERS[args.browser]
    Path.home().mkdir(exist_ok=True)
    version = subprocess.check_output([exe, '--version'], text=True, timeout=10).strip()
    match = re.fullmatch(pattern + r'[\d.]+', version)
    if not match:
        parser.error('Unexpected browser version')
    profile = args.browser + match[1]
    cli_version = subprocess.check_output([CLI, '--version'], text=True).splitlines()[0]
    if profile not in subprocess.check_output([CLI, '--list-profiles'], text=True).splitlines():
        parser.error(f'No corresponding profile for {version}')
    certificate()
    browsers = [sample(args.browser, profile) for _ in range(3)]
    clients = [sample(None, profile) for _ in range(3)]
    fields = {key: compare([b[key] for b in browsers], [c[key] for c in clients]) for key in browsers[0]}
    print(json.dumps({'browser': version, 'client': cli_version, 'profile': profile,
                      'samples_per_client': len(browsers), 'fields': fields}, indent=2))


if __name__ == '__main__':
    main()
