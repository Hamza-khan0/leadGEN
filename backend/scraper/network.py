import http.client
import ipaddress
import select
import socket
import time
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from urllib.parse import quote, urljoin, urlsplit
from datetime import datetime, timezone

from protego import Protego

BOT = "leadGEN/0.1"
HOP_BY_HOP = {
    "proxy-connection", "proxy-authenticate", "proxy-authorization", "connection",
    "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
}


class SourceError(Exception):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def address(url: str, allowed_hosts: set[str]) -> tuple[str, str, int]:
    try:
        if any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
            raise ValueError
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").casefold()
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        if (parsed.scheme not in {"http", "https"} or host not in allowed_hosts
                or parsed.username is not None or parsed.password is not None
                or port not in {80, 443}):
            raise ValueError
        return parsed.scheme, host, port
    except (ValueError, UnicodeError):
        raise SourceError("source_out_of_scope") from None


def public_connection(host: str, port: int, timeout: float) -> socket.socket:
    try:
        addresses = list(dict.fromkeys(
            (family, sockaddr)
            for family, _, _, _, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ))
    except OSError:
        raise SourceError("source_unreachable", retryable=True) from None
    if not addresses or any(
        not (ip := ipaddress.ip_address(sockaddr[0].split("%", 1)[0])).is_global or ip.is_multicast
        for _, sockaddr in addresses
    ):
        raise SourceError("source_out_of_scope")
    for family, sockaddr in addresses:
        connection = socket.socket(family, socket.SOCK_STREAM)
        try:
            connection.settimeout(timeout)
            connection.connect(sockaddr)
            return connection
        except OSError:
            connection.close()
    raise SourceError("source_unreachable", retryable=True)


def check_status(status: int, headers=None) -> None:
    if status in {401, 403, 407, 451}:
        raise SourceError("access_restricted")
    if status == 429 or (status == 503 and headers and headers.get("Retry-After")):
        raise SourceError("rate_limited")
    if status >= 500 or status in {408, 425}:
        raise SourceError("source_unavailable", retryable=True)
    if not 200 <= status < 300:
        raise SourceError("source_http_error")


class NetworkPolicy:
    def __init__(self, allowed_hosts: list[str], *, minimum_delay: float = 1.0) -> None:
        self.hosts = {host.encode("idna").decode("ascii").casefold() for host in allowed_hosts}
        self.minimum_delay = minimum_delay
        self._rules: dict[tuple[str, str, int], Protego] = {}
        self._last_request: dict[str, float] = {}
        self._rules_lock = Lock()
        self.seed_host: str | None = None

    def start_seed(self, url: str) -> str:
        _, self.seed_host, _ = address(url, self.hosts)
        return self.seed_host

    def browser_address(self, url: str) -> tuple[str, str, int]:
        return address(url, {self.seed_host} if self.seed_host is not None else set())

    def authorize_browser_request(self, url: str, method: str) -> None:
        self.browser_address(url)
        if method not in {"GET", "HEAD"}:
            raise SourceError("source_access_method")
        self.check_robots(url)

    def fetch(self, url: str, method: str, *, limit: int, headers=None) -> tuple[int, list, bytes]:
        scheme, host, port = address(url, self.hosts)
        parsed = urlsplit(url)
        target = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parsed.query:
            target += "?" + quote(parsed.query, safe="/%?:@!$&'()*+,;=-._~")
        connection_class = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        connection = connection_class(host, port, timeout=8)
        connection._create_connection = lambda *_args, **_kwargs: public_connection(host, port, 8)
        try:
            connection.request(method, target, headers=headers or {"User-Agent": BOT})
            response = connection.getresponse()
            payload = response.read(limit + 1) if limit else b""
            if len(payload) > limit:
                raise SourceError("source_response_too_large")
            return response.status, response.getheaders(), payload
        except (OSError, http.client.HTTPException, UnicodeError):
            raise SourceError("source_unreachable", retryable=True) from None
        finally:
            connection.close()

    def _robot_rules(self, url: str) -> Protego:
        key = address(url, self.hosts)
        if key in self._rules:
            return self._rules[key]
        robots = urljoin(url, "/robots.txt")
        for _ in range(6):
            status, pairs, body = self.fetch(robots, "GET", limit=524288)
            self._last_request[key[1]] = time.monotonic()
            headers = {name.casefold(): value for name, value in pairs}
            if status not in {301, 302, 303, 307, 308} or "location" not in headers:
                break
            robots = urljoin(robots, headers["location"])
            if address(robots, self.hosts)[1] != key[1]:
                raise SourceError("robots_redirect_out_of_scope")
        if status in {404, 410}:
            rules = Protego.parse("")
        else:
            check_status(status)
            rules = Protego.parse(body.decode("utf-8-sig", errors="replace"))
        self._rules[key] = rules
        return rules

    def check_robots(self, url: str) -> Protego:
        with self._rules_lock:
            rules = self._robot_rules(url)
        if not rules.can_fetch(url, BOT):
            raise SourceError("robots_disallowed")
        window = rules.visit_time(BOT)
        if window is not None:
            current = datetime.now(timezone.utc).time()
            start, end = window
            within_window = start <= current <= end if start <= end else current >= start or current <= end
            if not within_window:
                raise SourceError("robots_visit_window")
        return rules

    def _pace(self, host: str, rules: Protego) -> None:
        rate = rules.request_rate(BOT)
        delay = max(self.minimum_delay, rules.crawl_delay(BOT) or 0, rate.seconds / rate.requests if rate and rate.requests else 0)
        elapsed = time.monotonic() - self._last_request.get(host, 0)
        if delay > elapsed:
            time.sleep(delay - elapsed)
        self._last_request[host] = time.monotonic()

    def prepare_page(self, url: str, seed_host: str) -> str:
        """Check each redirect and fetch status before the browser visits the document."""
        for _ in range(6):
            _, host, _ = address(url, self.hosts)
            if host != seed_host:
                raise SourceError("source_redirect_out_of_scope")
            rules = self.check_robots(url)
            self._pace(host, rules)
            status, pairs, _ = self.fetch(url, "HEAD", limit=0)
            if status in {405, 501}:
                self._pace(host, rules)
                status, pairs, _ = self.fetch(url, "GET", limit=0)
            headers = http.client.HTTPMessage()
            for name, value in pairs:
                headers[name] = value
            if status in {301, 302, 303, 307, 308} and headers.get("Location"):
                url = urljoin(url, headers["Location"])
                continue
            check_status(status, headers)
            self._pace(host, rules)
            return url
        raise SourceError("source_redirect_limit")


class _ProxyServer(ThreadingHTTPServer):
    daemon_threads = True


@contextmanager
def browser_proxy(policy: NetworkPolicy):
    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send_error(self, code, message=None, explain=None):
            with suppress(OSError):
                super().send_error(code, message, explain)

        def do_CONNECT(self):
            try:
                _, host, port = policy.browser_address("https://" + self.path)
                with public_connection(host, port, 8) as upstream:
                    self.send_response(200, "Connection established")
                    self.end_headers()
                    self._relay(upstream)
            except SourceError:
                self.send_error(403)
            except OSError:
                return

        def _relay(self, upstream):
            sockets = (self.connection, upstream)
            self.connection.settimeout(8)
            remaining = 20 * 1024 * 1024
            while remaining > 0:
                readable, _, _ = select.select(sockets, (), (), 12)
                if not readable:
                    return
                for reader in readable:
                    data = reader.recv(min(65536, remaining))
                    if not data:
                        return
                    remaining -= len(data)
                    (upstream if reader is self.connection else self.connection).sendall(data)
                    if remaining <= 0:
                        return

        def do_GET(self):
            self._forward("GET")

        def do_HEAD(self):
            self._forward("HEAD")

        def _forward(self, method):
            try:
                policy.authorize_browser_request(self.path, method)
                headers = {name: self.headers[name] for name in (
                    "User-Agent", "Accept", "Accept-Language", "Accept-Encoding", "Cookie", "Referer",
                ) if name in self.headers}
                status, pairs, body = policy.fetch(self.path, method, limit=8 * 1024 * 1024, headers=headers)
            except SourceError:
                self.send_error(403)
                return
            connection_fields = {
                field.strip().casefold() for name, value in pairs if name.casefold() == "connection"
                for field in value.split(",")
            }
            with suppress(OSError):
                self.send_response(status)
                excluded = HOP_BY_HOP | connection_fields | {"content-length"}
                for name, value in pairs:
                    if name.casefold() not in excluded and "\r" not in value and "\n" not in value:
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if method == "GET":
                    self.wfile.write(body)

    with _ProxyServer(("127.0.0.1", 0), Proxy) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=2)
