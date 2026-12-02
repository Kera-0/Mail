import base64
from contextlib import contextmanager
import http.client
import socketserver
import struct
import threading
import unittest

import httpx

from socks_bridge import SOCKSBridge, read_exact


class FakeSOCKS(socketserver.BaseRequestHandler):
    def handle(self):
        connection = self.request
        self.server.connections += 1
        try:
            if read_exact(connection, 3) != b"\x05\x01\x02":
                return
            connection.sendall(b"\x05\x02")
            version, username_length = read_exact(connection, 2)
            username = read_exact(connection, username_length)
            password = read_exact(connection, read_exact(connection, 1)[0])
            if username != b"test-user" or password != b"test-password":
                connection.sendall(b"\x01\x01")
                return
            connection.sendall(b"\x01\x00")
            version, command, reserved, address_type = read_exact(connection, 4)
            if address_type != 3:
                return
            host = read_exact(connection, read_exact(connection, 1)[0]).decode()
            port = struct.unpack("!H", read_exact(connection, 2))[0]
            self.server.targets.append((host, port))
            connection.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            if self.server.http:
                request = b""
                while b"\r\n\r\n" not in request:
                    request += connection.recv(4096)
                self.server.http_requests.append(request)
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")
            else:
                while True:
                    data = connection.recv(4096)
                    if not data:
                        return
                    connection.sendall(data)
        except OSError:
            pass


@contextmanager
def fake_gateway(http=False):
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSOCKS)
    server.daemon_threads = True
    server.connections = 0
    server.targets = []
    server.http_requests = []
    server.http = http
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    try:
        yield server, {"server": f"socks5://127.0.0.1:{server.server_address[1]}",
                       "username": "test-user", "password": "test-password"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class SOCKSBridgeTests(unittest.TestCase):
    def tunnel(self, local):
        from urllib.parse import urlsplit
        address = urlsplit(local["server"])
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=5)
        auth = base64.b64encode(f"{local['username']}:{local['password']}".encode()).decode()
        connection.set_tunnel("target.example", 443, headers={"Proxy-Authorization": "Basic " + auth})
        return connection

    def test_authenticated_connect_and_byte_relay(self):
        with fake_gateway() as (gateway, config), SOCKSBridge(config) as local:
            connection = self.tunnel(local)
            try:
                connection.connect()
                connection.sock.sendall(b"hello through tunnel")
                self.assertEqual(read_exact(connection.sock, 20), b"hello through tunnel")
                self.assertEqual(gateway.targets, [("target.example", 443)])
            finally:
                connection.close()

    def test_regular_http_does_not_forward_local_credentials(self):
        with fake_gateway(http=True) as (gateway, config), SOCKSBridge(config) as local:
            proxy = httpx.Proxy(local["server"], auth=(local["username"], local["password"]))
            with httpx.Client(proxy=proxy, trust_env=False, timeout=5) as client:
                response = client.get("http://target.example/test?q=1")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.text, "OK")
            self.assertIn(b"GET /test?q=1 HTTP/1.1", gateway.http_requests[0])
            self.assertNotIn(b"Proxy-Authorization", gateway.http_requests[0])
            self.assertNotIn(local["password"].encode(), gateway.http_requests[0])

    def test_local_auth_required_before_upstream_connection(self):
        with fake_gateway(http=True) as (gateway, config), SOCKSBridge(config) as local:
            with httpx.Client(proxy=local["server"], trust_env=False, timeout=5) as client:
                self.assertEqual(client.get("http://target.example/").status_code, 407)
            self.assertEqual(gateway.connections, 0)

    def test_bad_upstream_auth_never_returns_successful_tunnel(self):
        with fake_gateway() as (gateway, config), SOCKSBridge({**config, "password": "wrong"}) as local:
            connection = self.tunnel(local)
            try:
                with self.assertRaises(OSError) as error:
                    connection.connect()
                self.assertIn("502", str(error.exception))
                self.assertEqual(gateway.targets, [])
            finally:
                connection.close()
