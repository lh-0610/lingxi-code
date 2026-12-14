"""Where the access token lives between runs."""
import json
import os
import stat

_APP_DIR = os.path.join(os.path.expanduser("~"), ".taskhub")
_TOKEN_FILE = "credentials.json"


def _token_path() -> str:
    return os.path.join(os.environ.get("TASKHUB_HOME", _APP_DIR), _TOKEN_FILE)


def save_token(token: dict) -> None:
    """把令牌写到用户目录下的 credentials.json，只有本人可读。"""
    path = _token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(token, f)
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, path)


def load_token() -> dict | None:
    try:
        with open(_token_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def clear_token() -> None:
    try:
        os.remove(_token_path())
    except FileNotFoundError:
        pass
