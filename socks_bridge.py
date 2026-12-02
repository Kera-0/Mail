"""Loopback HTTP proxy forwarding exclusively through an authenticated SOCKS5 gateway."""

import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import secrets
import select
import socket
import struct
import threading
from urllib.parse import urlsplit


def read_exact(connection, count):
    data = b""
    while len(data) < count:
        part = connection.recv(count - len(data))
        if not part:
            raise OSError("SOCKS gateway closed the connection")
        data += part
    return data


def open_socks_tunnel(config, host, port):
    gateway = urlsplit(config["server"])
    connection = socket.create_connection((gateway.hostname, gateway.port), timeout=15)
    try:
        username = config.get("username", "").encode("utf-8")
        password = config.get("password", "").encode("utf-8")
        if max(len(username), len(password)) > 255:
            raise ValueError("SOCKS credentials exceed protocol limits")
        method = 2 if username else 0
        connection.sendall(bytes((5, 1, method)))
        if read_exact(connection, 2) != bytes((5, method)):
            raise OSError("SOCKS authentication method rejected")
        if method == 2:
            connection.sendall(bytes((1, len(username))) + username + bytes((len(password),)) + password)
            if read_exact(connection, 2) != b"\x01\x00":
                raise OSError("SOCKS authentication rejected")
        try:
            address = ipaddress.ip_address(host)
            target = bytes((1 if address.version == 4 else 4,)) + address.packed
        except ValueError:
            name = host.encode("idna")
            if len(name) > 255:
                raise ValueError("Target hostname too long")
            target = bytes((3, len(name))) + name
        connection.sendall(b"\x05\x01\x00" + target + struct.pack("!H", port))
        version, reply, reserved, address_type = read_exact(connection, 4)
        if version != 5 or reply != 0:
            raise OSError("SOCKS gateway rejected the connection")
        lengths = {1: 4, 4: 16}
        count = read_exact(connection, 1)[0] if address_type == 3 else lengths.get(address_type)
        if count is None:
            raise OSError("Invalid SOCKS gateway reply")
        read_exact(connection, count + 2)
        return connection
    except Exception:
        connection.close()
        raise


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def authorized(self):
        actual = self.headers.get("Proxy-Authorization", "")
        if not hmac.compare_digest(actual, self.server.authorization):
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="Local EA proxy"')
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return False
        return True

    def relay(self, upstream):
        while not self.server.stopping.is_set():
            readable, _, _ = select.select([self.connection, upstream], [], [], 0.5)
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                (upstream if source is self.connection else self.connection).sendall(data)

    def do_CONNECT(self):
        self.close_connection = True
        if not self.authorized():
            return
        connected = False
        try:
            target = urlsplit("//" + self.path)
            if not target.hostname or target.username or target.password:
                raise ValueError("Invalid CONNECT target")
            with open_socks_tunnel(self.server.upstream, target.hostname, target.port or 443) as upstream:
                self.send_response(200, "Connection Established")
                self.end_headers()
                connected = True
                self.relay(upstream)
        except (OSError, ValueError):
            if not connected:
                self.send_error(502, "SOCKS upstream unavailable")

    def forward_http(self):
        self.close_connection = True
        if not self.authorized():
            return
        connected = False
        try:
            target = urlsplit(self.path)
            if target.scheme != "http" or not target.hostname or target.username or target.password:
                self.send_error(400, "Expected an absolute HTTP URL")
                return
            if self.headers.get("Transfer-Encoding"):
                self.send_error(501, "Use HTTPS CONNECT for streamed requests")
                return
            content_length = int(self.headers.get("Content-Length", 0))
            if not 0 <= content_length <= 8 * 1024 * 1024:
                self.send_error(413)
                return
            body = self.rfile.read(content_length)
            with open_socks_tunnel(self.server.upstream, target.hostname, target.port or 80) as upstream:
                path = (target.path or "/") + ("?" + target.query if target.query else "")
                headers = [(key, value) for key, value in self.headers.items()
                           if key.lower() not in {"proxy-authorization", "proxy-connection", "connection"}]
                request = f"{self.command} {path} HTTP/1.1\r\n"
                request += "".join(f"{key}: {value}\r\n" for key, value in headers)
                request += "Connection: close\r\n\r\n"
                upstream.sendall(request.encode("iso-8859-1") + body)
                connected = True
                self.relay(upstream)
        except (OSError, ValueError):
            if not connected:
                self.send_error(502, "SOCKS upstream unavailable")

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = forward_http


class SOCKSBridge:
    def __init__(self, config):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BridgeHandler)
        self.server.daemon_threads = True
        self.server.upstream = config
        self.server.stopping = threading.Event()
        self.username = "ea-browser"
        self.password = secrets.token_urlsafe(24)
        basic = base64.b64encode(f"{self.username}:{self.password}".encode()).decode("ascii")
        self.server.authorization = "Basic " + basic
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.1}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return {"server": f"http://127.0.0.1:{self.server.server_port}",
                "username": self.username, "password": self.password}

    def __exit__(self, *args):
        self.server.stopping.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
