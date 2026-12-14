"""Thin JSON-over-HTTP client used by every service module."""
import json
import random
import time
import urllib.error
import urllib.request

RETRY_STATUSES = {429, 502, 503, 504}


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status
        self.body = body


class HttpClient:
    def __init__(self, timeout: float = 10.0, max_attempts: int = 4, base_delay: float = 0.5):
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.default_headers = {"Content-Type": "application/json", "User-Agent": "taskhub/1.4"}

    def get(self, url: str, headers: dict | None = None) -> dict:
        return self.request("GET", url, headers=headers)

    def post(self, url: str, json: dict | None = None, headers: dict | None = None) -> dict:
        return self.request("POST", url, body=json, headers=headers)

    def request(self, method: str, url: str, body=None, headers=None) -> dict:
        """Send one request; transient failures are retried with exponential backoff."""
        last_error = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                return self._send_once(method, url, body, headers)
            except HttpError as e:
                if e.status not in RETRY_STATUSES:
                    raise
                last_error = e
            except urllib.error.URLError as e:
                last_error = HttpError(0, str(e.reason))
            if attempt < self.max_attempts:
                time.sleep(self._backoff_delay(attempt))
        raise last_error

    def _backoff_delay(self, attempt: int) -> float:
        # 指数退避加随机抖动：0.5s、1s、2s……再乘 0.8~1.2，避免大量客户端同时重试
        return self.base_delay * (2 ** (attempt - 1)) * random.uniform(0.8, 1.2)

    def _send_once(self, method, url, body, headers) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={**self.default_headers, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            raise HttpError(e.code, e.read().decode("utf-8", "replace")) from e
        return json.loads(raw) if raw else {}
