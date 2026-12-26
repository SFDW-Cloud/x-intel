"""SQLite + FTS5 persistent knowledge base for tweets, authors, watchlists, and run logs."""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import AuthorProfile, MediaItem, TweetMetrics, TweetRecord, WatchTarget, utc_now_iso

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


class IntelStorage:
    """Local persistent store with automatic deduplication, metric history, and hybrid FTS5 search."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tweets (
                    tweet_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    author_username TEXT NOT NULL DEFAULT '',
                    author_name TEXT NOT NULL DEFAULT '',
                    author_id TEXT NOT NULL DEFAULT '',
                    author_followers INTEGER NOT NULL DEFAULT 0,
                    author_verified INTEGER NOT NULL DEFAULT 0,
                    author_avatar TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    created_timestamp INTEGER NOT NULL DEFAULT 0,
                    lang TEXT NOT NULL DEFAULT '',
                    conversation_id TEXT NOT NULL DEFAULT '',
                    in_reply_to_tweet_id TEXT NOT NULL DEFAULT '',
                    in_reply_to_username TEXT NOT NULL DEFAULT '',
                    is_retweet INTEGER NOT NULL DEFAULT 0,
                    is_quote INTEGER NOT NULL DEFAULT 0,
                    is_reply INTEGER NOT NULL DEFAULT 0,
                    is_article INTEGER NOT NULL DEFAULT 0,
                    article_title TEXT NOT NULL DEFAULT '',
                    likes INTEGER NOT NULL DEFAULT 0,
                    retweets INTEGER NOT NULL DEFAULT 0,
                    replies INTEGER NOT NULL DEFAULT 0,
                    quotes INTEGER NOT NULL DEFAULT 0,
                    bookmarks INTEGER NOT NULL DEFAULT 0,
                    views INTEGER,
                    hashtags_json TEXT NOT NULL DEFAULT '[]',
                    mentions_json TEXT NOT NULL DEFAULT '[]',
                    urls_json TEXT NOT NULL DEFAULT '[]',
                    media_json TEXT NOT NULL DEFAULT '[]',
                    quoted_tweet_json TEXT,
                    community_note TEXT,
                    source_provider TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    collected_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_tweets_author ON tweets(author_username COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS idx_tweets_created_ts ON tweets(created_timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_tweets_conv ON tweets(conversation_id);
                CREATE INDEX IF NOT EXISTS idx_tweets_likes ON tweets(likes DESC);

                CREATE VIRTUAL TABLE IF NOT EXISTS tweets_fts USING fts5(
                    tweet_id UNINDEXED,
                    text,
                    author_username,
                    author_name,
                    hashtags,
                    tags,
                    notes,
                    article_title,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS authors (
                    username_lower TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    followers_count INTEGER NOT NULL DEFAULT 0,
                    following_count INTEGER NOT NULL DEFAULT 0,
                    tweet_count INTEGER NOT NULL DEFAULT 0,
                    verified INTEGER NOT NULL DEFAULT 0,
                    verified_type TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    banner_url TEXT NOT NULL DEFAULT '',
                    website TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    profile_url TEXT NOT NULL DEFAULT '',
                    pinned_tweet_id TEXT NOT NULL DEFAULT '',
                    source_provider TEXT NOT NULL DEFAULT '',
                    collected_at TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS tweet_metric_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tweet_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    likes INTEGER NOT NULL DEFAULT 0,
                    retweets INTEGER NOT NULL DEFAULT 0,
                    replies INTEGER NOT NULL DEFAULT 0,
                    quotes INTEGER NOT NULL DEFAULT 0,
                    bookmarks INTEGER NOT NULL DEFAULT 0,
                    views INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_metric_history_tid ON tweet_metric_history(tweet_id, captured_at DESC);

                CREATE TABLE IF NOT EXISTS watch_targets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_type TEXT NOT NULL,
                    value TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    provider_override TEXT NOT NULL DEFAULT 'auto',
                    interval_minutes INTEGER NOT NULL DEFAULT 60,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_synced_at TEXT NOT NULL DEFAULT '',
                    last_status TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT '',
                    UNIQUE(target_type, value COLLATE NOCASE)
                );

                CREATE TABLE IF NOT EXISTS collection_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_type TEXT NOT NULL,
                    target TEXT NOT NULL,
                    provider_used TEXT NOT NULL DEFAULT '',
                    fetched_count INTEGER NOT NULL DEFAULT 0,
                    stored_new INTEGER NOT NULL DEFAULT 0,
                    stored_updated INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS discovered_pools (
                    username_lower TEXT PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    followers_count INTEGER NOT NULL DEFAULT 0,
                    market TEXT NOT NULL DEFAULT 'en',
                    discovery_reason TEXT NOT NULL DEFAULT '',
                    sample_tweet_id TEXT NOT NULL DEFAULT '',
                    sample_tweet_url TEXT NOT NULL DEFAULT '',
                    sample_text TEXT NOT NULL DEFAULT '',
                    sample_likes INTEGER NOT NULL DEFAULT 0,
                    sample_views INTEGER NOT NULL DEFAULT 0,
                    outlier_ratio REAL NOT NULL DEFAULT 0.0,
                    quoted_by_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'new',
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    first_seen_at TEXT NOT NULL DEFAULT '',
                    last_seen_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_discovered_pools_market ON discovered_pools(market, status);
                CREATE INDEX IF NOT EXISTS idx_discovered_pools_outlier ON discovered_pools(outlier_ratio DESC);
                """
            )

    def _row_to_tweet(self, row: sqlite3.Row) -> TweetRecord:
        media_raw = json.loads(row["media_json"] or "[]")
        media = [MediaItem(**m) if isinstance(m, dict) else MediaItem(url=str(m)) for m in media_raw]
        quoted = json.loads(row["quoted_tweet_json"]) if row["quoted_tweet_json"] else None
        return TweetRecord(
            tweet_id=row["tweet_id"],
            url=row["url"],
            text=row["text"],
            author_username=row["author_username"],
            author_name=row["author_name"],
            author_id=row["author_id"],
            author_followers=row["author_followers"],
            author_verified=bool(row["author_verified"]),
            author_avatar=row["author_avatar"],
            created_at=row["created_at"],
            created_timestamp=row["created_timestamp"],
            lang=row["lang"],
            conversation_id=row["conversation_id"],
            in_reply_to_tweet_id=row["in_reply_to_tweet_id"],
            in_reply_to_username=row["in_reply_to_username"],
            is_retweet=bool(row["is_retweet"]),
            is_quote=bool(row["is_quote"]),
            is_reply=bool(row["is_reply"]),
            is_article=bool(row["is_article"]),
            article_title=row["article_title"],
            metrics=TweetMetrics(
                likes=row["likes"],
                retweets=row["retweets"],
                replies=row["replies"],
                quotes=row["quotes"],
                bookmarks=row["bookmarks"],
                views=row["views"],
            ),
            hashtags=json.loads(row["hashtags_json"] or "[]"),
            mentions=json.loads(row["mentions_json"] or "[]"),
            urls=json.loads(row["urls_json"] or "[]"),
            media=media,
            quoted_tweet=quoted,
            community_note=row["community_note"],
            source_provider=row["source_provider"],
            tags=json.loads(row["tags_json"] or "[]"),
            notes=row["notes"],
            collected_at=row["collected_at"],
            raw=json.loads(row["raw_json"] or "{}"),
        )

    def _sync_fts(self, conn: sqlite3.Connection, tweet: TweetRecord, tags: list[str], notes: str) -> None:
        conn.execute("DELETE FROM tweets_fts WHERE tweet_id = ?", (tweet.tweet_id,))
        conn.execute(
            """
            INSERT INTO tweets_fts(tweet_id, text, author_username, author_name, hashtags, tags, notes, article_title)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tweet.tweet_id,
                tweet.text,
                tweet.author_username,
                tweet.author_name,
                " ".join(tweet.hashtags),
                " ".join(tags),
                notes,
                tweet.article_title,
            ),
        )

    def upsert_tweets(self, tweets: list[TweetRecord], extra_tags: Optional[list[str]] = None) -> tuple[int, int]:
        """Deduplicate and upsert tweets; returns (new_count, updated_count)."""
        if not tweets:
            return 0, 0

        now = utc_now_iso()
        new_count = 0
        updated_count = 0
        extra_tags_clean = [t.strip() for t in (extra_tags or []) if t and t.strip()]

        with self._connect() as conn:
            for tw in tweets:
                if not tw.tweet_id:
                    continue
                existing = conn.execute(
                    "SELECT tags_json, notes, likes, retweets, replies, views, collected_at FROM tweets WHERE tweet_id = ?",
                    (tw.tweet_id,),
                ).fetchone()

                merged_tags: list[str] = []
                existing_notes = ""
                collected_at = tw.collected_at or now

                if existing:
                    updated_count += 1
                    old_tags = json.loads(existing["tags_json"] or "[]")
                    merged_tags = list(dict.fromkeys([*old_tags, *tw.tags, *extra_tags_clean]))
                    existing_notes = tw.notes or existing["notes"] or ""
                    collected_at = existing["collected_at"] or collected_at

                    metrics_changed = (
                        existing["likes"] != tw.metrics.likes
                        or existing["retweets"] != tw.metrics.retweets
                        or existing["replies"] != tw.metrics.replies
                        or existing["views"] != tw.metrics.views
                    )
                    if metrics_changed:
                        conn.execute(
                            """
                            INSERT INTO tweet_metric_history(tweet_id, captured_at, likes, retweets, replies, quotes, bookmarks, views)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                tw.tweet_id,
                                now,
                                tw.metrics.likes,
                                tw.metrics.retweets,
                                tw.metrics.replies,
                                tw.metrics.quotes,
                                tw.metrics.bookmarks,
                                tw.metrics.views,
                            ),
                        )
                else:
                    new_count += 1
                    merged_tags = list(dict.fromkeys([*tw.tags, *extra_tags_clean]))
                    existing_notes = tw.notes or ""
                    conn.execute(
                        """
                        INSERT INTO tweet_metric_history(tweet_id, captured_at, likes, retweets, replies, quotes, bookmarks, views)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tw.tweet_id,
                            now,
                            tw.metrics.likes,
                            tw.metrics.retweets,
                            tw.metrics.replies,
                            tw.metrics.quotes,
                            tw.metrics.bookmarks,
                            tw.metrics.views,
                        ),
                    )

                tw.tags = merged_tags
                tw.notes = existing_notes
                tw.collected_at = collected_at

                conn.execute(
                    """
                    INSERT INTO tweets(
                        tweet_id, url, text, author_username, author_name, author_id,
                        author_followers, author_verified, author_avatar,
                        created_at, created_timestamp, lang,
                        conversation_id, in_reply_to_tweet_id, in_reply_to_username,
                        is_retweet, is_quote, is_reply, is_article, article_title,
                        likes, retweets, replies, quotes, bookmarks, views,
                        hashtags_json, mentions_json, urls_json, media_json,
                        quoted_tweet_json, community_note, source_provider,
                        tags_json, notes, collected_at, updated_at, raw_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?, ?, ?
                    )
                    ON CONFLICT(tweet_id) DO UPDATE SET
                        url = CASE WHEN excluded.url != '' THEN excluded.url ELSE tweets.url END,
                        text = CASE WHEN length(excluded.text) >= length(tweets.text) THEN excluded.text ELSE tweets.text END,
                        author_username = CASE WHEN excluded.author_username != '' THEN excluded.author_username ELSE tweets.author_username END,
                        author_name = CASE WHEN excluded.author_name != '' THEN excluded.author_name ELSE tweets.author_name END,
                        author_id = CASE WHEN excluded.author_id != '' THEN excluded.author_id ELSE tweets.author_id END,
                        author_followers = MAX(excluded.author_followers, tweets.author_followers),
                        author_verified = MAX(excluded.author_verified, tweets.author_verified),
                        author_avatar = CASE WHEN excluded.author_avatar != '' THEN excluded.author_avatar ELSE tweets.author_avatar END,
                        created_at = CASE WHEN excluded.created_at != '' THEN excluded.created_at ELSE tweets.created_at END,
                        created_timestamp = CASE WHEN excluded.created_timestamp > 0 THEN excluded.created_timestamp ELSE tweets.created_timestamp END,
                        lang = CASE WHEN excluded.lang != '' THEN excluded.lang ELSE tweets.lang END,
                        conversation_id = CASE WHEN excluded.conversation_id != '' THEN excluded.conversation_id ELSE tweets.conversation_id END,
                        in_reply_to_tweet_id = CASE WHEN excluded.in_reply_to_tweet_id != '' THEN excluded.in_reply_to_tweet_id ELSE tweets.in_reply_to_tweet_id END,
                        in_reply_to_username = CASE WHEN excluded.in_reply_to_username != '' THEN excluded.in_reply_to_username ELSE tweets.in_reply_to_username END,
                        is_retweet = excluded.is_retweet,
                        is_quote = excluded.is_quote,
                        is_reply = excluded.is_reply,
                        is_article = MAX(excluded.is_article, tweets.is_article),
                        article_title = CASE WHEN excluded.article_title != '' THEN excluded.article_title ELSE tweets.article_title END,
                        likes = MAX(excluded.likes, tweets.likes),
                        retweets = MAX(excluded.retweets, tweets.retweets),
                        replies = MAX(excluded.replies, tweets.replies),
                        quotes = MAX(excluded.quotes, tweets.quotes),
                        bookmarks = MAX(excluded.bookmarks, tweets.bookmarks),
                        views = COALESCE(excluded.views, tweets.views),
                        hashtags_json = CASE WHEN excluded.hashtags_json != '[]' THEN excluded.hashtags_json ELSE tweets.hashtags_json END,
                        mentions_json = CASE WHEN excluded.mentions_json != '[]' THEN excluded.mentions_json ELSE tweets.mentions_json END,
                        urls_json = CASE WHEN excluded.urls_json != '[]' THEN excluded.urls_json ELSE tweets.urls_json END,
                        media_json = CASE WHEN excluded.media_json != '[]' THEN excluded.media_json ELSE tweets.media_json END,
                        quoted_tweet_json = COALESCE(excluded.quoted_tweet_json, tweets.quoted_tweet_json),
                        community_note = COALESCE(excluded.community_note, tweets.community_note),
                        source_provider = excluded.source_provider,
                        tags_json = excluded.tags_json,
                        notes = excluded.notes,
                        updated_at = excluded.updated_at,
                        raw_json = CASE WHEN excluded.raw_json != '{}' THEN excluded.raw_json ELSE tweets.raw_json END
                    """,
                    (
                        tw.tweet_id,
                        tw.url,
                        tw.text,
                        tw.author_username,
                        tw.author_name,
                        tw.author_id,
                        tw.author_followers,
                        int(tw.author_verified),
                        tw.author_avatar,
                        tw.created_at,
                        tw.created_timestamp,
                        tw.lang,
                        tw.conversation_id or tw.tweet_id,
                        tw.in_reply_to_tweet_id,
                        tw.in_reply_to_username,
                        int(tw.is_retweet),
                        int(tw.is_quote),
                        int(tw.is_reply),
                        int(tw.is_article),
                        tw.article_title,
                        tw.metrics.likes,
                        tw.metrics.retweets,
                        tw.metrics.replies,
                        tw.metrics.quotes,
                        tw.metrics.bookmarks,
                        tw.metrics.views,
                        json.dumps(tw.hashtags, ensure_ascii=False),
                        json.dumps(tw.mentions, ensure_ascii=False),
                        json.dumps(tw.urls, ensure_ascii=False),
                        json.dumps([m.model_dump() for m in tw.media], ensure_ascii=False),
                        json.dumps(tw.quoted_tweet, ensure_ascii=False) if tw.quoted_tweet else None,
                        tw.community_note,
                        tw.source_provider,
                        json.dumps(merged_tags, ensure_ascii=False),
                        existing_notes,
                        collected_at,
                        now,
                        json.dumps(tw.raw, ensure_ascii=False),
                    ),
                )
                self._sync_fts(conn, tw, merged_tags, existing_notes)

        return new_count, updated_count

    def upsert_author(self, profile: AuthorProfile) -> None:
        if not profile.username:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO authors(
                    username_lower, user_id, username, display_name, description,
                    followers_count, following_count, tweet_count, verified, verified_type,
                    avatar_url, banner_url, website, location, created_at, profile_url,
                    pinned_tweet_id, source_provider, collected_at, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username_lower) DO UPDATE SET
                    user_id = CASE WHEN excluded.user_id != '' THEN excluded.user_id ELSE authors.user_id END,
                    username = excluded.username,
                    display_name = excluded.display_name,
                    description = excluded.description,
                    followers_count = excluded.followers_count,
                    following_count = excluded.following_count,
                    tweet_count = excluded.tweet_count,
                    verified = excluded.verified,
                    verified_type = excluded.verified_type,
                    avatar_url = excluded.avatar_url,
                    banner_url = excluded.banner_url,
                    website = excluded.website,
                    location = excluded.location,
                    created_at = excluded.created_at,
                    profile_url = excluded.profile_url,
                    pinned_tweet_id = excluded.pinned_tweet_id,
                    source_provider = excluded.source_provider,
                    collected_at = excluded.collected_at,
                    raw_json = excluded.raw_json
                """,
                (
                    profile.username.lower(),
                    profile.user_id,
                    profile.username,
                    profile.display_name,
                    profile.description,
                    profile.followers_count,
                    profile.following_count,
                    profile.tweet_count,
                    int(profile.verified),
                    profile.verified_type,
                    profile.avatar_url,
                    profile.banner_url,
                    profile.website,
                    profile.location,
                    profile.created_at,
                    profile.profile_url or f"https://x.com/{profile.username}",
                    profile.pinned_tweet_id,
                    profile.source_provider,
                    profile.collected_at or utc_now_iso(),
                    json.dumps(profile.raw, ensure_ascii=False),
                ),
            )

    def get_author(self, username: str) -> Optional[AuthorProfile]:
        key = username.lstrip("@").strip().lower()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM authors WHERE username_lower = ?", (key,)).fetchone()
        if not row:
            return None
        return AuthorProfile(
            user_id=row["user_id"],
            username=row["username"],
            display_name=row["display_name"],
            description=row["description"],
            followers_count=row["followers_count"],
            following_count=row["following_count"],
            tweet_count=row["tweet_count"],
            verified=bool(row["verified"]),
            verified_type=row["verified_type"],
            avatar_url=row["avatar_url"],
            banner_url=row["banner_url"],
            website=row["website"],
            location=row["location"],
            created_at=row["created_at"],
            profile_url=row["profile_url"],
            pinned_tweet_id=row["pinned_tweet_id"],
            source_provider=row["source_provider"],
            collected_at=row["collected_at"],
            raw=json.loads(row["raw_json"] or "{}"),
        )

    def get_tweet(self, tweet_id: str) -> Optional[TweetRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tweets WHERE tweet_id = ?", (tweet_id,)).fetchone()
        return self._row_to_tweet(row) if row else None

    def update_tweet_annotation(
        self,
        tweet_id: str,
        *,
        tags: Optional[list[str]] = None,
        notes: Optional[str] = None,
    ) -> Optional[TweetRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tweets WHERE tweet_id = ?", (tweet_id,)).fetchone()
            if not row:
                return None
            tw = self._row_to_tweet(row)
            new_tags = list(dict.fromkeys([t.strip() for t in tags if t.strip()])) if tags is not None else tw.tags
            new_notes = notes if notes is not None else tw.notes
            conn.execute(
                "UPDATE tweets SET tags_json = ?, notes = ?, updated_at = ? WHERE tweet_id = ?",
                (json.dumps(new_tags, ensure_ascii=False), new_notes, utc_now_iso(), tweet_id),
            )
            tw.tags = new_tags
            tw.notes = new_notes
            self._sync_fts(conn, tw, new_tags, new_notes)
            return tw

    def delete_tweet(self, tweet_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tweets WHERE tweet_id = ?", (tweet_id,))
            conn.execute("DELETE FROM tweets_fts WHERE tweet_id = ?", (tweet_id,))
            return cur.rowcount > 0

    def search_local(
        self,
        *,
        query: str = "",
        author: str = "",
        tag: str = "",
        min_likes: Optional[int] = None,
        since: str = "",
        until: str = "",
        sort: str = "latest",
        limit: int = 50,
        offset: int = 0,
    ) -> list[TweetRecord]:
        """Hybrid local search supporting FTS5 full-text matching and CJK substring matching."""
        conditions: list[str] = []
        params: list[Any] = []
        use_fts = False

        clean_q = (query or "").strip()
        if clean_q:
            if CJK_RE.search(clean_q):
                # Substring search works reliably for CJK terms without an external tokenizer
                tokens = [tok for tok in re.split(r"\s+", clean_q) if tok]
                for tok in tokens:
                    like_pat = f"%{tok}%"
                    conditions.append(
                        "(t.text LIKE ? OR t.author_username LIKE ? OR t.author_name LIKE ? OR t.notes LIKE ? OR t.tags_json LIKE ? OR t.article_title LIKE ?)"
                    )
                    params.extend([like_pat] * 6)
            else:
                fts_tokens = [re.sub(r'["\'*():^]', "", tok) for tok in re.split(r"\s+", clean_q) if tok]
                fts_expr = " ".join(f'"{tok}"*' for tok in fts_tokens if tok)
                if fts_expr:
                    use_fts = True
                    conditions.append("tweets_fts MATCH ?")
                    params.append(fts_expr)

        if author.strip():
            conditions.append("lower(t.author_username) = lower(?)")
            params.append(author.lstrip("@").strip())

        if tag.strip():
            conditions.append("t.tags_json LIKE ?")
            params.append(f'%"{tag.strip()}"%')

        if min_likes is not None and min_likes > 0:
            conditions.append("t.likes >= ?")
            params.append(min_likes)

        if since.strip():
            conditions.append("t.created_at >= ?")
            params.append(since.strip())

        if until.strip():
            until_norm = until.strip()
            if len(until_norm) == 10:
                until_norm += "T23:59:59Z"
            conditions.append("t.created_at <= ?")
            params.append(until_norm)

        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        if sort == "likes":
            order_by = "ORDER BY t.likes DESC, t.created_timestamp DESC"
        elif sort == "relevance" and use_fts:
            order_by = "ORDER BY bm25(tweets_fts), t.created_timestamp DESC"
        else:
            order_by = "ORDER BY t.created_timestamp DESC, t.collected_at DESC"

        if use_fts:
            sql = f"""
                SELECT t.*
                FROM tweets t
                JOIN tweets_fts ON tweets_fts.tweet_id = t.tweet_id
                {where_clause}
                {order_by}
                LIMIT ? OFFSET ?
            """
        else:
            sql = f"""
                SELECT t.*
                FROM tweets t
                {where_clause}
                {order_by}
                LIMIT ? OFFSET ?
            """

        params.extend([limit, offset])

        with self._connect() as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                # Fallback to LIKE if FTS syntax encounters edge characters
                fallback_like = f"%{clean_q}%"
                rows = conn.execute(
                    "SELECT * FROM tweets WHERE text LIKE ? OR notes LIKE ? ORDER BY created_timestamp DESC LIMIT ? OFFSET ?",
                    (fallback_like, fallback_like, limit, offset),
                ).fetchall()

        return [self._row_to_tweet(r) for r in rows]

    # ---------- Watchlist CRUD ----------

    def list_watch_targets(self, enabled_only: bool = False) -> list[WatchTarget]:
        sql = "SELECT * FROM watch_targets"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [
            WatchTarget(
                id=r["id"],
                target_type=r["target_type"],
                value=r["value"],
                label=r["label"],
                provider_override=r["provider_override"],
                interval_minutes=r["interval_minutes"],
                enabled=bool(r["enabled"]),
                last_synced_at=r["last_synced_at"],
                last_status=r["last_status"],
                tags=json.loads(r["tags_json"] or "[]"),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def add_watch_target(self, target: WatchTarget) -> WatchTarget:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO watch_targets(
                    target_type, value, label, provider_override, interval_minutes, enabled, tags_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_type, value COLLATE NOCASE) DO UPDATE SET
                    label = CASE WHEN excluded.label != '' THEN excluded.label ELSE watch_targets.label END,
                    provider_override = excluded.provider_override,
                    interval_minutes = excluded.interval_minutes,
                    enabled = excluded.enabled,
                    tags_json = excluded.tags_json
                """,
                (
                    target.target_type,
                    target.value.strip(),
                    target.label.strip() or target.value.strip(),
                    target.provider_override or "auto",
                    target.interval_minutes,
                    int(target.enabled),
                    json.dumps(target.tags, ensure_ascii=False),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM watch_targets WHERE target_type = ? AND lower(value) = lower(?)",
                (target.target_type, target.value.strip()),
            ).fetchone()
        return WatchTarget(
            id=row["id"],
            target_type=row["target_type"],
            value=row["value"],
            label=row["label"],
            provider_override=row["provider_override"],
            interval_minutes=row["interval_minutes"],
            enabled=bool(row["enabled"]),
            last_synced_at=row["last_synced_at"],
            last_status=row["last_status"],
            tags=json.loads(row["tags_json"] or "[]"),
            created_at=row["created_at"],
        )

    def mark_watch_synced(self, watch_id: int, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE watch_targets SET last_synced_at = ?, last_status = ? WHERE id = ?",
                (utc_now_iso(), status[:300], watch_id),
            )

    def toggle_watch_target(self, watch_id: int, enabled: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE watch_targets SET enabled = ? WHERE id = ?", (int(enabled), watch_id))
            return cur.rowcount > 0

    def delete_watch_target(self, watch_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM watch_targets WHERE id = ?", (watch_id,))
            return cur.rowcount > 0

    # ---------- Anti-Bubble Discovered Wild Pools ----------

    def upsert_discovered_pool(
        self,
        *,
        username: str,
        display_name: str = "",
        followers_count: int = 0,
        market: str = "en",
        discovery_reason: str = "",
        sample_tweet_id: str = "",
        sample_tweet_url: str = "",
        sample_text: str = "",
        sample_likes: int = 0,
        sample_views: int = 0,
        outlier_ratio: float = 0.0,
        quoted_by_count: int = 0,
    ) -> dict[str, Any]:
        uname = (username or "").strip().lstrip("@")
        ulow = uname.lower()
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO discovered_pools(
                    username_lower, username, display_name, followers_count, market,
                    discovery_reason, sample_tweet_id, sample_tweet_url, sample_text,
                    sample_likes, sample_views, outlier_ratio, quoted_by_count,
                    status, hit_count, first_seen_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', 1, ?, ?)
                ON CONFLICT(username_lower) DO UPDATE SET
                    username = excluded.username,
                    display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE discovered_pools.display_name END,
                    followers_count = MAX(excluded.followers_count, discovered_pools.followers_count),
                    market = CASE WHEN excluded.market != 'other' THEN excluded.market ELSE discovered_pools.market END,
                    discovery_reason = CASE WHEN excluded.outlier_ratio >= discovered_pools.outlier_ratio THEN excluded.discovery_reason ELSE discovered_pools.discovery_reason END,
                    sample_tweet_id = CASE WHEN excluded.sample_likes >= discovered_pools.sample_likes THEN excluded.sample_tweet_id ELSE discovered_pools.sample_tweet_id END,
                    sample_tweet_url = CASE WHEN excluded.sample_likes >= discovered_pools.sample_likes THEN excluded.sample_tweet_url ELSE discovered_pools.sample_tweet_url END,
                    sample_text = CASE WHEN excluded.sample_likes >= discovered_pools.sample_likes THEN excluded.sample_text ELSE discovered_pools.sample_text END,
                    sample_likes = MAX(excluded.sample_likes, discovered_pools.sample_likes),
                    sample_views = MAX(excluded.sample_views, discovered_pools.sample_views),
                    outlier_ratio = MAX(excluded.outlier_ratio, discovered_pools.outlier_ratio),
                    quoted_by_count = MAX(excluded.quoted_by_count, discovered_pools.quoted_by_count),
                    hit_count = discovered_pools.hit_count + 1,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    ulow,
                    uname,
                    display_name,
                    int(followers_count or 0),
                    market or "en",
                    discovery_reason[:300],
                    sample_tweet_id,
                    sample_tweet_url,
                    sample_text[:300],
                    int(sample_likes or 0),
                    int(sample_views or 0),
                    float(outlier_ratio or 0.0),
                    int(quoted_by_count or 0),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM discovered_pools WHERE username_lower = ?", (ulow,)).fetchone()
        return dict(row)

    def list_discovered_pools(
        self,
        *,
        market: str = "all",
        status: str = "all",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if market and market != "all":
            conds.append("market = ?")
            params.append(market.strip().lower())
        if status and status != "all":
            conds.append("status = ?")
            params.append(status.strip().lower())
        where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
        params.append(max(1, min(int(limit or 30), 200)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM discovered_pools
                {where_sql}
                ORDER BY quoted_by_count DESC, outlier_ratio DESC, sample_likes DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def update_discovered_pool_status(self, username: str, status: str) -> Optional[dict[str, Any]]:
        ulow = (username or "").strip().lstrip("@").lower()
        with self._connect() as conn:
            conn.execute(
                "UPDATE discovered_pools SET status = ?, last_seen_at = ? WHERE username_lower = ?",
                (status, utc_now_iso(), ulow),
            )
            row = conn.execute("SELECT * FROM discovered_pools WHERE username_lower = ?", (ulow,)).fetchone()
        return dict(row) if row else None

    # ---------- Run Logs & Stats ----------

    def record_run(
        self,
        *,
        run_type: str,
        target: str,
        provider_used: str,
        fetched_count: int,
        stored_new: int,
        stored_updated: int,
        status: str = "ok",
        error: str = "",
        started_at: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO collection_runs(
                    run_type, target, provider_used, fetched_count, stored_new, stored_updated,
                    status, error, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_type,
                    target[:300],
                    provider_used,
                    fetched_count,
                    stored_new,
                    stored_updated,
                    status,
                    error[:500],
                    started_at or now,
                    now,
                ),
            )

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM collection_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_metric_histories_batch(self, tweet_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        cleaned = list(dict.fromkeys(str(t).strip() for t in (tweet_ids or []) if str(t).strip()))
        if not cleaned:
            return {}
        out: dict[str, list[dict[str, Any]]] = {}
        with self._connect() as conn:
            for i in range(0, len(cleaned), 200):
                chunk = cleaned[i : i + 200]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT tweet_id, captured_at, likes, retweets, replies, quotes, bookmarks, views
                    FROM tweet_metric_history
                    WHERE tweet_id IN ({placeholders})
                    ORDER BY id ASC
                    """,
                    tuple(chunk),
                ).fetchall()
                for r in rows:
                    out.setdefault(str(r["tweet_id"]), []).append(dict(r))
        return out

    def get_outbound_replies_by_author(self, author_username: str, limit: int = 250) -> list[dict[str, Any]]:
        u = (author_username or "").strip().lstrip("@").lower()
        if not u:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT tweet_id, text, in_reply_to_tweet_id, in_reply_to_username, created_at
                FROM tweets
                WHERE lower(author_username) = ? AND in_reply_to_username != ''
                ORDER BY created_timestamp DESC
                LIMIT ?
                """,
                (u, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            total_tweets = conn.execute("SELECT COUNT(*) FROM tweets").fetchone()[0]
            total_authors = conn.execute("SELECT COUNT(*) FROM authors").fetchone()[0]
            total_watches = conn.execute("SELECT COUNT(*) FROM watch_targets").fetchone()[0]
            enabled_watches = conn.execute("SELECT COUNT(*) FROM watch_targets WHERE enabled = 1").fetchone()[0]
            discovered_pools_count = conn.execute("SELECT COUNT(*) FROM discovered_pools").fetchone()[0]
            top_authors = [
                {"username": r["author_username"], "count": r["cnt"], "total_likes": r["sum_likes"]}
                for r in conn.execute(
                    """
                    SELECT author_username, COUNT(*) as cnt, SUM(likes) as sum_likes
                    FROM tweets
                    WHERE author_username != ''
                    GROUP BY lower(author_username)
                    ORDER BY cnt DESC, sum_likes DESC
                    LIMIT 10
                    """
                ).fetchall()
            ]
            by_provider = [
                {"provider": r["source_provider"], "count": r["cnt"]}
                for r in conn.execute(
                    "SELECT source_provider, COUNT(*) as cnt FROM tweets GROUP BY source_provider ORDER BY cnt DESC"
                ).fetchall()
            ]
            # Collect tag counts
            tag_counts: dict[str, int] = {}
            for r in conn.execute("SELECT tags_json FROM tweets WHERE tags_json != '[]'").fetchall():
                for t in json.loads(r["tags_json"] or "[]"):
                    tag_counts[t] = tag_counts.get(t, 0) + 1
            top_tags = [
                {"tag": k, "count": v}
                for k, v in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True)[:15]
            ]

        return {
            "total_tweets": total_tweets,
            "total_authors": total_authors,
            "total_watches": total_watches,
            "enabled_watches": enabled_watches,
            "discovered_pools_count": discovered_pools_count,
            "top_authors": top_authors,
            "by_provider": by_provider,
            "top_tags": top_tags,
            "db_path": str(self.db_path),
        }
