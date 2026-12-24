"""Abstract base class and exception hierarchy for X.com data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..config import AppConfig
from ..models import AuthorProfile, ProviderHealth, SearchSpec, ThreadResult, TweetRecord


class ProviderError(Exception):
    """Base error raised by any X data provider."""


class ProviderNotConfiguredError(ProviderError):
    """Raised when a provider requires credentials or setup that are not yet configured."""


class ProviderAuthRequiredError(ProviderError):
    """Raised when user login or manual challenge verification is required."""


class ProviderUnsupportedError(ProviderError):
    """Raised when a provider does not support a specific operation."""


class ProviderRateLimitError(ProviderError):
    """Raised when upstream API returns HTTP 429 rate limit."""


class BaseProvider(ABC):
    name: str = "base"
    display_name: str = "Base Provider"
    requires_key: bool = False

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    @abstractmethod
    def health(self) -> ProviderHealth:
        """Return static/lightweight readiness status of this provider."""

    @abstractmethod
    async def search(self, spec: SearchSpec) -> list[TweetRecord]:
        """Search tweets matching the structured SearchSpec."""

    @abstractmethod
    async def get_user_profile(self, username: str) -> Optional[AuthorProfile]:
        """Fetch profile metadata for a given username."""

    @abstractmethod
    async def get_user_tweets(
        self,
        username: str,
        *,
        limit: int = 20,
        include_replies: bool = False,
    ) -> tuple[Optional[AuthorProfile], list[TweetRecord]]:
        """Fetch profile and recent tweets for a given username."""

    @abstractmethod
    async def get_tweet(self, tweet_id: str, username: Optional[str] = None) -> Optional[TweetRecord]:
        """Fetch a single tweet by ID."""

    @abstractmethod
    async def get_thread(
        self,
        tweet_id: str,
        *,
        username: Optional[str] = None,
        max_replies: int = 30,
    ) -> ThreadResult:
        """Fetch full author thread and top replies around a tweet."""

    async def get_list_tweets(self, list_id: str, *, limit: int = 30) -> list[TweetRecord]:
        """Fetch recent tweets from an X List ID."""
        raise ProviderUnsupportedError(f"{self.display_name} does not support fetching X Lists directly.")
