"""Login sessions against the TaskHub account service."""
import threading
import time

from ..net.http_client import HttpClient, HttpError
from .token_store import clear_token, load_token, save_token

LOGIN_TIMEOUT_S = 15
REFRESH_MARGIN_S = 60


class LoginTimeout(Exception):
    """The account service did not answer the login request in time."""


class InvalidCredentials(Exception):
    pass


class SessionManager:
    """Keeps the current user's access token valid for the rest of the app."""

    def __init__(self, client: HttpClient, account_url: str):
        self.client = client
        self.account_url = account_url.rstrip("/")
        self._token = load_token()
        self._lock = threading.Lock()

    def login(self, username: str, password: str) -> dict:
        """Sign in with username and password and persist the issued token."""
        result = {}
        done = threading.Event()

        def _call():
            try:
                result["resp"] = self.client.post(
                    f"{self.account_url}/login",
                    json={"username": username, "password": password},
                )
            except HttpError as e:
                result["error"] = e
            finally:
                done.set()

        threading.Thread(target=_call, daemon=True).start()
        self._wait_for_login(done)
        if "error" in result:
            if result["error"].status == 401:
                raise InvalidCredentials(username)
            raise result["error"]
        token = result["resp"]["token"]
        with self._lock:
            self._token = token
            save_token(token)
        return token

    def _wait_for_login(self, done: threading.Event) -> None:
        # 账号服务偶尔卡住：超过 LOGIN_TIMEOUT_S 还没回应就放弃，让界面提示用户重试
        if not done.wait(LOGIN_TIMEOUT_S):
            raise LoginTimeout(f"login did not finish within {LOGIN_TIMEOUT_S}s")

    def is_expired(self, now: float | None = None) -> bool:
        if not self._token:
            return True
        now = time.time() if now is None else now
        return self._token["expires_at"] - REFRESH_MARGIN_S <= now

    def refresh(self) -> dict:
        """Exchange the refresh token for a new access token before it expires."""
        with self._lock:
            if not self._token:
                raise InvalidCredentials("not logged in")
            resp = self.client.post(
                f"{self.account_url}/refresh",
                json={"refresh_token": self._token["refresh_token"]},
            )
            self._token = resp["token"]
            save_token(self._token)
            return self._token

    def logout(self) -> None:
        with self._lock:
            self._token = None
            clear_token()

    def auth_header(self) -> dict:
        if self.is_expired():
            self.refresh()
        return {"Authorization": f"Bearer {self._token['access_token']}"}
