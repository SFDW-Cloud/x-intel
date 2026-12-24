"""Shared async HTTP client helper with automatic proxy and polite retry logic."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import httpx

from .config import AppConfig

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def create_async_client(
    config: AppConfig,
    headers: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    """Create a configured httpx.AsyncClient honoring system/custom proxy settings."""
    merged_headers = {
        "User-Agent": DEFAULT_UA,
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    }
    if headers:
        merged_headers.update(headers)

    proxy = config.resolved_proxy()
    kwargs: dict[str, Any] = {
        "headers": merged_headers,
        "timeout": httpx.Timeout(timeout or config.request_timeout_seconds),
        "follow_redirects": follow_redirects,
    }
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.AsyncClient(**kwargs)


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retries: int = 2,
    backoff_seconds: float = 1.0,
    **kwargs: Any,
) -> httpx.Response:
    """Perform an HTTP request with light exponential backoff on transient 5xx/network errors."""
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            resp = await client.request(method, url, **kwargs)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < retries:
                retry_after = resp.headers.get("Retry-After")
                delay = backoff_seconds * (2**attempt)
                if retry_after and retry_after.isdigit():
                    delay = min(float(retry_after), 8.0)
                await asyncio.sleep(delay)
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(backoff_seconds * (2**attempt))
                continue
            raise
    assert last_exc is not None
    raise last_exc
