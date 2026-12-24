---
name: x-intel-research
description: >-
  Headless AI-native X.com (Twitter) intelligence research workflow using x-intel MCP tools.
  Use whenever the user asks to search X.com posts, search creators/accounts, reverse-lookup numeric
  User/Tweet/List/Community IDs, pull live global trending posts, mine full threads and top replies,
  sync bookmarks or watchlists, search the local SQLite FTS5 knowledge base, or export Markdown digests.
---

# X-Intel Headless X.com Intelligence Workflow

Use the `x-intel` MCP tools silently in the background to collect, analyze, and archive X.com intelligence:

- **Check health & stats**: `x_status`
- **Search posts**: `x_search` (supports `from_users`, `min_likes`, `lang`, `since`, `until`, `sort`)
- **Search creators**: `x_search_users`
- **Profile & numeric User ID reverse lookup**: `x_lookup_user` (accepts `@handle`, URL, or numeric `user_id`)
- **Creator timelines & tabs**: `x_user_timeline` (`tab="originals"|"highlights"|"articles"|"tweets"`)
- **Live global trends (no login needed)**: `x_trending`
- **Single post / X Article / 4K video URL**: `x_get_tweet`
- **Full Thread + top replies**: `x_get_thread` (`export_markdown=true` optional)
- **Lists / Public Communities / Bookmarks**: `x_list_tweets`, `x_community_tweets`, `x_bookmarks`
- **Personal timelines & raw GraphQL**: `x_home_timeline`, `x_followers`, `x_following`, `x_likes`, `x_notifications`, `x_explore`, `x_raw_query`
- **Watchlist & local SQLite FTS5 KB**: `x_watchlist_manage`, `x_watchlist_sync`, `x_kb_search`, `x_kb_annotate`, `x_export_digest`
