"""Configuration loader with .env, config.json, and automatic Windows proxy discovery."""

from __future__ import annotations

import json
import os
import platform
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv_into_dict(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
    except OSError:
        pass
    return values


def detect_system_proxy() -> Optional[str]:
    """Detect active HTTP/HTTPS proxy from environment or Windows Internet Settings."""
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val

    if platform.system().lower() == "windows":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if int(enabled) == 1:
                    server, _ = winreg.QueryValueEx(key, "ProxyServer")
                    server_str = str(server).strip()
                    if not server_str:
                        return None
                    # Handle semicolon-separated protocol map like "http=127.0.0.1:10808;https=127.0.0.1:10808"
                    if "=" in server_str:
                        mapping = {}
                        for part in server_str.split(";"):
                            if "=" in part:
                                proto, addr = part.split("=", 1)
                                mapping[proto.strip().lower()] = addr.strip()
                        chosen = mapping.get("https") or mapping.get("http") or next(iter(mapping.values()), "")
                    else:
                        chosen = server_str
                    if chosen and "://" not in chosen:
                        chosen = f"http://{chosen}"
                    return chosen or None
        except Exception:
            return None
    return None


def detect_browser_executable() -> Optional[str]:
    """Find installed Chrome or Edge executable on Windows/macOS/Linux."""
    candidates: list[str] = []
    if platform.system().lower() == "windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.join(local_app, r"Google\Chrome\Application\chrome.exe"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ]
        )
    elif platform.system().lower() == "darwin":
        candidates.extend(
            [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            ]
        )
    else:
        candidates.extend(
            [
                "/usr/bin/google-chrome",
                "/usr/bin/chromium",
                "/usr/bin/chromium-browser",
                "/usr/bin/microsoft-edge",
            ]
        )
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


class AppConfig(BaseModel):
    data_dir: str = Field(default_factory=lambda: str(PROJECT_ROOT / "data"))
    default_provider: str = "auto"
    provider_order: list[str] = Field(
        default_factory=lambda: ["x_api", "twitterapi_io", "apify", "x_graphql", "browser", "public"]
    )
    proxy_url: str = "auto"
    xrev_dir: str = ""

    # Multi-account cookie pool: [{"label": "acc1", "auth_token": "...", "ct0": "..."}]
    cookie_pool: list[dict[str, str]] = Field(default_factory=list)

    # Official X API v2
    x_bearer_token: str = ""

    # Third-party providers
    twitterapi_io_key: str = ""
    apify_token: str = ""
    apify_actor_id: str = "apidojo/tweet-scraper"

    # Local authenticated browser session (Playwright Headless / CDP / Cookies)
    browser_cdp_url: str = ""
    browser_profile_dir: str = ""
    browser_executable_path: str = ""
    browser_headless: bool = True
    x_auth_token: str = ""
    x_ct0: str = ""

    # Optional self-hosted RSSHub / Nitter mirror bases (leave empty by default to avoid dead mirror timeouts)
    rss_instances: list[str] = Field(default_factory=list)

    # Optional OpenAI-compatible LLM for automated digests
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"

    # Web dashboard & background scheduler
    web_host: str = "127.0.0.1"
    web_port: int = 18765
    sync_interval_minutes: int = 0
    request_timeout_seconds: float = 20.0

    def resolved_data_dir(self) -> Path:
        path = Path(self.data_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def db_path(self) -> Path:
        return self.resolved_data_dir() / "x_intel.db"

    def exports_dir(self) -> Path:
        path = self.resolved_data_dir() / "exports"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolved_browser_profile_dir(self) -> Path:
        if self.browser_profile_dir:
            path = Path(self.browser_profile_dir)
        else:
            path = self.resolved_data_dir() / "browser_profile"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolved_browser_executable(self) -> Optional[str]:
        if self.browser_executable_path and os.path.isfile(self.browser_executable_path):
            return self.browser_executable_path
        return detect_browser_executable()

    def resolved_proxy(self) -> Optional[str]:
        val = (self.proxy_url or "").strip()
        if not val or val.lower() == "auto":
            return detect_system_proxy()
        if val.lower() in {"none", "off", "direct", "false"}:
            return None
        return val

    def masked_dict(self) -> dict[str, Any]:
        """Return safe config dictionary with secrets redacted for display."""
        data = self.model_dump()
        for secret_key in ("x_bearer_token", "twitterapi_io_key", "apify_token", "llm_api_key", "x_auth_token", "x_ct0"):
            raw = data.get(secret_key, "")
            if raw:
                data[secret_key] = f"{raw[:4]}...{raw[-4:]}" if len(raw) > 10 else "******"
                data[f"{secret_key}_configured"] = True
            else:
                data[f"{secret_key}_configured"] = False
        if data.get("cookie_pool"):
            redacted_pool = []
            for item in data["cookie_pool"]:
                if isinstance(item, dict):
                    tok = item.get("auth_token", "")
                    redacted_pool.append(
                        {
                            "label": item.get("label", "account"),
                            "auth_token": (f"{tok[:4]}...{tok[-4:]}" if len(tok) > 10 else "******") if tok else "",
                        }
                    )
            data["cookie_pool"] = redacted_pool
            data["cookie_pool_size"] = len(redacted_pool)
        else:
            data["cookie_pool_size"] = 1 if data.get("x_auth_token_configured") else 0
        data["resolved_proxy"] = self.resolved_proxy()
        data["resolved_browser_executable"] = self.resolved_browser_executable()
        data["db_path"] = str(self.db_path())
        return data


def _config_file_path(data_dir: Optional[str] = None) -> Path:
    base = Path(data_dir) if data_dir else Path(os.environ.get("X_INTEL_DATA_DIR", str(PROJECT_ROOT / "data")))
    base.mkdir(parents=True, exist_ok=True)
    return base / "config.json"


def load_config(data_dir: Optional[str] = None) -> AppConfig:
    """Load config merging defaults < config.json < .env < process environment variables."""
    dotenv_vals = _load_dotenv_into_dict(PROJECT_ROOT / ".env")
    effective_data_dir = (
        data_dir
        or os.environ.get("X_INTEL_DATA_DIR")
        or dotenv_vals.get("X_INTEL_DATA_DIR")
        or str(PROJECT_ROOT / "data")
    )
    cfg_path = _config_file_path(effective_data_dir)
    merged: dict[str, Any] = {"data_dir": effective_data_dir}

    if cfg_path.is_file():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                merged.update(saved)
        except (OSError, json.JSONDecodeError):
            pass

    env_map = {
        "X_INTEL_DEFAULT_PROVIDER": "default_provider",
        "X_INTEL_PROXY": "proxy_url",
        "X_INTEL_XREV_DIR": "xrev_dir",
        "X_BEARER_TOKEN": "x_bearer_token",
        "TWITTERAPI_IO_KEY": "twitterapi_io_key",
        "APIFY_TOKEN": "apify_token",
        "APIFY_ACTOR_ID": "apify_actor_id",
        "X_INTEL_BROWSER_CDP_URL": "browser_cdp_url",
        "X_INTEL_BROWSER_PROFILE_DIR": "browser_profile_dir",
        "X_INTEL_BROWSER_EXECUTABLE": "browser_executable_path",
        "X_INTEL_BROWSER_HEADLESS": "browser_headless",
        "X_AUTH_TOKEN": "x_auth_token",
        "X_CT0": "x_ct0",
        "X_INTEL_LLM_BASE_URL": "llm_base_url",
        "X_INTEL_LLM_API_KEY": "llm_api_key",
        "X_INTEL_LLM_MODEL": "llm_model",
        "X_INTEL_WEB_HOST": "web_host",
        "X_INTEL_WEB_PORT": "web_port",
        "X_INTEL_SYNC_INTERVAL": "sync_interval_minutes",
    }

    for env_key, field_name in env_map.items():
        val = os.environ.get(env_key)
        if val is None or val == "":
            val = dotenv_vals.get(env_key)
        if val is not None and val != "":
            if field_name == "browser_headless":
                merged[field_name] = str(val).lower() not in {"0", "false", "no"}
            elif field_name in {"web_port", "sync_interval_minutes"}:
                try:
                    merged[field_name] = int(val)
                except ValueError:
                    pass
            else:
                merged[field_name] = val

    merged["data_dir"] = effective_data_dir
    return AppConfig(**merged)


def save_config_updates(updates: dict[str, Any], data_dir: Optional[str] = None) -> AppConfig:
    """Persist partial config updates to data/config.json while preserving existing secrets unless explicitly changed."""
    current = load_config(data_dir=data_dir)
    cfg_path = _config_file_path(current.data_dir)

    disk_data: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                disk_data.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass

    allowed_fields = set(AppConfig.model_fields.keys()) - {"data_dir"}
    secret_fields = {"x_bearer_token", "twitterapi_io_key", "apify_token", "llm_api_key", "x_auth_token", "x_ct0"}

    for key, value in updates.items():
        if key not in allowed_fields or value is None:
            continue
        # Ignore masked placeholders coming back from UI forms
        if key in secret_fields and isinstance(value, str):
            trimmed = value.strip()
            if trimmed == "******" or ("..." in trimmed and len(trimmed) < 20):
                continue
        disk_data[key] = value

    cfg_path.write_text(json.dumps(disk_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_config(data_dir=current.data_dir)
