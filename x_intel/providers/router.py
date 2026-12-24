"""Smart provider router with explicit selection, priority ordering, and transparent fallback."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, TypeVar

from ..config import AppConfig
from ..models import AuthorProfile, ProviderHealth, SearchSpec, ThreadResult, TweetRecord
from .apify_provider import ApifyProvider
from .base import (
    BaseProvider,
    ProviderAuthRequiredError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderUnsupportedError,
)
from .browser_provider import BrowserSessionProvider
from .public_provider import PublicProvider
from .twitterapi_io_provider import TwitterApiIoProvider
from .x_api_provider import XApiV2Provider
from .x_graphql_provider import XGraphQLProvider

T = TypeVar("T")


class ProviderRouter:
    """Manages all pluggable X.com providers and handles auto-routing & graceful degradation."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.providers: dict[str, BaseProvider] = {
            "x_api": XApiV2Provider(config),
            "twitterapi_io": TwitterApiIoProvider(config),
            "apify": ApifyProvider(config),
            "x_graphql": XGraphQLProvider(config),
            "browser": BrowserSessionProvider(config),
            "public": PublicProvider(config),
        }

    def reload(self, config: AppConfig) -> None:
        self.config = config
        for p in self.providers.values():
            p.config = config

    def get(self, name: str) -> BaseProvider:
        key = (name or "").strip().lower()
        if key not in self.providers:
            raise ProviderError(f"未知数据源 '{name}'，可选项：{', '.join(self.providers.keys())}, auto")
        return self.providers[key]

    def health_report(self) -> list[ProviderHealth]:
        ordered = [p for p in self.config.provider_order if p in self.providers]
        for k in self.providers:
            if k not in ordered:
                ordered.append(k)
        return [self.providers[k].health() for k in ordered]

    def _candidate_order(self, requested_provider: str) -> list[BaseProvider]:
        choice = (requested_provider or self.config.default_provider or "auto").strip().lower()
        if choice != "auto":
            return [self.get(choice)]

        candidates: list[BaseProvider] = []
        for name in self.config.provider_order:
            prov = self.providers.get(name)
            if not prov:
                continue
            h = prov.health()
            if h.configured and h.available:
                candidates.append(prov)
        # Always keep public provider as final fallback
        if self.providers["public"] not in candidates:
            candidates.append(self.providers["public"])
        return candidates

    async def _dispatch(
        self,
        requested_provider: str,
        fn: Callable[[BaseProvider], Awaitable[T]],
    ) -> tuple[T, str, list[str], list[str]]:
        """Execute operation across candidate providers.

        Returns (result, provider_used, fallback_chain, warnings).
        """
        candidates = self._candidate_order(requested_provider)
        explicit = (requested_provider or self.config.default_provider or "auto").strip().lower() != "auto"
        fallback_chain: list[str] = []
        warnings: list[str] = []
        last_error: Exception | None = None

        for prov in candidates:
            fallback_chain.append(prov.name)
            try:
                result = await fn(prov)
                return result, prov.name, fallback_chain, warnings
            except (ProviderNotConfiguredError, ProviderUnsupportedError, ProviderAuthRequiredError, ProviderError) as exc:
                last_error = exc
                if explicit:
                    raise
                warnings.append(f"[{prov.name}] 未成功，自动降级下一数据源：{exc}")
            except Exception as exc:
                last_error = exc
                if explicit:
                    raise ProviderError(f"[{prov.name}] 执行异常: {exc}") from exc
                warnings.append(f"[{prov.name}] 发生异常，自动降级：{exc}")

        raise ProviderError(f"所有数据源均失败（尝试路径：{' -> '.join(fallback_chain)}）：{last_error}")

    async def search(self, spec: SearchSpec) -> tuple[list[TweetRecord], str, list[str], list[str]]:
        return await self._dispatch(spec.provider, lambda p: p.search(spec))

    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
        provider: str = "auto",
    ) -> tuple[tuple[AuthorProfile | None, list[TweetRecord]], str, list[str], list[str]]:
        return await self._dispatch(
            provider,
            lambda p: p.get_user_tweets(username, limit=limit, include_replies=include_replies),
        )

    async def get_user_profile(
        self,
        username: str,
        *,
        provider: str = "auto",
    ) -> tuple[AuthorProfile | None, str, list[str], list[str]]:
        return await self._dispatch(provider, lambda p: p.get_user_profile(username))

    async def get_tweet(
        self,
        tweet_id: str,
        *,
        username: str | None = None,
        provider: str = "auto",
    ) -> tuple[TweetRecord | None, str, list[str], list[str]]:
        return await self._dispatch(provider, lambda p: p.get_tweet(tweet_id, username=username))

    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: str | None = None,
        max_replies: int = 30,
        provider: str = "auto",
    ) -> tuple[ThreadResult, str, list[str], list[str]]:
        return await self._dispatch(
            provider,
            lambda p: p.get_thread(tweet_id, username=username, max_replies=max_replies),
        )

    async def get_list_tweets(
        self,
        list_id: str,
        *,
        limit: int = 30,
        provider: str = "auto",
    ) -> tuple[list[TweetRecord], str, list[str], list[str]]:
        return await self._dispatch(provider, lambda p: p.get_list_tweets(list_id, limit=limit))

    def browser_provider(self) -> BrowserSessionProvider:
        prov = self.providers["browser"]
        assert isinstance(prov, BrowserSessionProvider)
        return prov

    def graphql_provider(self) -> XGraphQLProvider:
        prov = self.providers["x_graphql"]
        assert isinstance(prov, XGraphQLProvider)
        return prov
