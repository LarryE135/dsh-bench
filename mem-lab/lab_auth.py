"""Shared access checks for the Python loopback bridges."""
import hmac
import re
import threading
import time
from urllib.parse import urlsplit


class ServiceAuth:
    """Bearer token + loopback Host/Origin + rate/concurrency gate for local bridges."""
    def __init__(self, token, port, allowed_origins=None, max_body_bytes=2 * 1024 * 1024,
                 max_concurrent=4, rate_limit_per_minute=600):
        if not isinstance(token, str) or len(token) < 16 or any(c.isspace() for c in token):
            raise ValueError('token must be at least 16 non-whitespace characters')
        self.token = token
        self.port = int(port)
        base = str(self.port)
        self.hosts = {'127.0.0.1:' + base, 'localhost:' + base, '[::1]:' + base}
        self.origins = {'http://127.0.0.1:' + base, 'http://localhost:' + base, 'http://[::1]:' + base}
        for origin in allowed_origins or []:
            norm = self._normalize_origin(origin)
            if not norm:
                raise ValueError(f'invalid allowed origin: {origin!r}')
            self.origins.add(norm)
        self.max_body_bytes = int(max_body_bytes)
        self.max_concurrent = int(max_concurrent)
        self.rate_limit_per_minute = int(rate_limit_per_minute)
        self.lock = threading.Lock()
        self.stamps = []
        self.in_flight = 0

    @staticmethod
    def _normalize_origin(value):
        try:
            u = urlsplit(str(value).strip())
        except Exception:
            return None
        if u.scheme not in ('http', 'https') or not u.netloc:
            return None
        return f'{u.scheme}://{u.netloc}'.lower()

    def admit(self, headers):
        """Return None when admitted (caller must release()), else (status, error, headers)."""
        host = (headers.get('Host') or '').strip().lower()
        if host not in self.hosts:
            return (403, 'bad_host', None)
        m = re.fullmatch(r'Bearer[ \t]+([^\s]+)[ \t]*', headers.get('Authorization') or '', re.IGNORECASE)
        if not m or not hmac.compare_digest(m.group(1).encode('utf-8'), self.token.encode('utf-8')):
            return (401, 'unauthorized', {'WWW-Authenticate': 'Bearer'})
        origin = headers.get('Origin')
        if origin is not None:
            if self._normalize_origin(origin) not in self.origins:
                return (403, 'bad_origin', None)
        elif (headers.get('Sec-Fetch-Site') or '').lower() == 'cross-site':
            return (403, 'cross_site_request', None)
        now = time.monotonic()
        with self.lock:
            self.stamps = [t for t in self.stamps if now - t < 60.0]
            if len(self.stamps) >= self.rate_limit_per_minute:
                return (429, 'rate_limited', {'Retry-After': '1'})
            if self.in_flight >= self.max_concurrent:
                return (429, 'too_many_concurrent', {'Retry-After': '1'})
            self.stamps.append(now)
            self.in_flight += 1
        return None

    def release(self):
        with self.lock:
            self.in_flight = max(0, self.in_flight - 1)
