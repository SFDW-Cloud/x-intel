"""Markdown research digest generator and optional OpenAI-compatible LLM summarizer."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig
from .http_client import create_async_client, request_with_retry
from .models import ThreadResult, TweetRecord


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", (value or "digest").strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return (cleaned[:48] or "digest")


def _fmt_metrics(tw: TweetRecord) -> str:
    m = tw.metrics
    parts = [f"❤️ {m.likes}", f"🔁 {m.retweets}", f"💬 {m.replies}"]
    if m.bookmarks:
        parts.append(f"🔖 {m.bookmarks}")
    if m.views is not None:
        parts.append(f"👁️ {m.views}")
    return " · ".join(parts)


def render_tweets_markdown(
    title: str,
    tweets: list[TweetRecord],
    *,
    summary_text: str = "",
    query_meta: Optional[dict[str, Any]] = None,
) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines: list[str] = [
        f"# {title}",
        "",
        f"> 生成时间：{now_str} | 收录推文：{len(tweets)} 条",
    ]
    if query_meta:
        meta_bits = [f"`{k}={v}`" for k, v in query_meta.items() if v not in (None, "", [], False)]
        if meta_bits:
            lines.append(f"> 筛选条件：{', '.join(meta_bits)}")
    lines.append("")

    if summary_text.strip():
        lines.extend(["## AI 核心摘要", "", summary_text.strip(), ""])

    # Quick stats block
    authors: dict[str, int] = {}
    for tw in tweets:
        if tw.author_username:
            authors[tw.author_username] = authors.get(tw.author_username, 0) + 1
    if authors:
        top_a = ", ".join(f"@{u} ({c})" for u, c in sorted(authors.items(), key=lambda kv: kv[1], reverse=True)[:8])
        lines.extend(["## 高频信息源", "", f"- {top_a}", ""])

    lines.extend(["## 精选推文原文", ""])
    for idx, tw in enumerate(tweets, 1):
        handle = f"@{tw.author_username}" if tw.author_username else "Unknown"
        display = f"{tw.author_name} ({handle})" if tw.author_name and tw.author_name != tw.author_username else handle
        lines.append(f"### {idx}. {display}")
        lines.append(f"- 时间：`{tw.created_at or 'N/A'}` | 互动：{_fmt_metrics(tw)} | 来源：`{tw.source_provider}`")
        lines.append(f"- 原链接：{tw.url}")
        if tw.tags:
            lines.append(f"- 标签：{', '.join(f'`{t}`' for t in tw.tags)}")
        lines.append("")
        if tw.article_title:
            lines.append(f"**[X Article] {tw.article_title}**")
            lines.append("")
        for para in (tw.text or "").splitlines():
            lines.append(f"> {para}" if para.strip() else ">")
        lines.append("")
        if tw.quoted_tweet:
            qt = tw.quoted_tweet
            lines.append(
                f"  - 引用推文 (@{qt.get('author_username', '')}): {str(qt.get('text', ''))[:240]} ({qt.get('url', '')})"
            )
        if tw.urls:
            lines.append(f"  - 附带链接：{', '.join(tw.urls[:5])}")
        if tw.community_note:
            lines.append(f"  - Community Note：{tw.community_note}")
        if tw.notes:
            lines.append(f"  - 研究笔记：{tw.notes}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_thread_markdown(result: ThreadResult) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    focus = result.focus_tweet
    title_user = f"@{focus.author_username}" if focus and focus.author_username else result.root_tweet_id
    lines = [
        f"# Thread 深挖归档：{title_user} ({result.root_tweet_id})",
        "",
        f"> 生成时间：{now_str} | 数据源：`{result.provider_used}` | 作者连载：{len(result.thread_tweets)} 条 | 高赞评论：{len(result.replies)} 条",
        "",
    ]
    if result.warnings:
        for w in result.warnings:
            lines.append(f"> [!NOTE] {w}")
        lines.append("")

    lines.extend(["## 一、作者完整 Thread 连载", ""])
    for idx, tw in enumerate(result.thread_tweets, 1):
        lines.append(f"### Part {idx} · @{tw.author_username} ({tw.created_at})")
        lines.append(f"- 互动：{_fmt_metrics(tw)} | [查看原贴]({tw.url})")
        lines.append("")
        lines.append(tw.text)
        lines.append("")
        if tw.quoted_tweet:
            qt = tw.quoted_tweet
            lines.append(f"> 引用 @{qt.get('author_username', '')}: {qt.get('text', '')}")
            lines.append("")

    if result.replies:
        lines.extend(["## 二、评论区高赞回复", ""])
        for idx, rep in enumerate(result.replies, 1):
            lines.append(f"### 评论 {idx} · @{rep.author_username} ({_fmt_metrics(rep)})")
            lines.append(f"- 时间：`{rep.created_at}` | [原贴]({rep.url})")
            lines.append("")
            lines.append(rep.text)
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


async def summarize_with_llm(
    config: AppConfig,
    title: str,
    tweets: list[TweetRecord],
    *,
    instruction: str = "",
) -> Optional[str]:
    """Optional LLM digest synthesis via any OpenAI-compatible Chat Completions endpoint."""
    base_url = config.llm_base_url.strip().rstrip("/")
    api_key = config.llm_api_key.strip()
    if not base_url or not api_key or not tweets:
        return None

    corpus_lines: list[str] = []
    for idx, tw in enumerate(tweets[:40], 1):
        corpus_lines.append(
            f"[{idx}] @{tw.author_username} ({tw.created_at}, likes={tw.metrics.likes}, rt={tw.metrics.retweets}): "
            f"{tw.text[:500]} | {tw.url}"
        )

    user_prompt = (
        f"主题：{title}\n"
        f"{('补充要求：' + instruction) if instruction else ''}\n\n"
        "请基于以下收集自 X.com 的原始推文，用简体中文输出一份精炼、客观、高信息密度的情报简报，包含：\n"
        "1. 核心结论与趋势（3~5 条要点）\n"
        "2. 关键动态与代表性观点（注明 @博主 与原贴链接）\n"
        "3. 值得继续跟进的线索或争议点\n\n"
        "原始推文：\n" + "\n".join(corpus_lines)
    )

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    async with create_async_client(
        config,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=60.0,
    ) as client:
        resp = await request_with_retry(
            client,
            "POST",
            endpoint,
            json={
                "model": config.llm_model or "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": "你是一名资深科技与行业情报研究员，擅长从社交媒体碎片信息中提炼结构化洞察。"},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.3,
            },
            retries=1,
        )
    if resp.status_code >= 400:
        return None
    data = resp.json()
    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        return str(((choices[0].get("message") or {}).get("content")) or "").strip() or None
    return None


def write_export_markdown(exports_dir: Path, title: str, content: str) -> Path:
    exports_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    fname = f"{ts}_{_slugify(title)}.md"
    out_path = exports_dir / fname
    out_path.write_text(content, encoding="utf-8")
    return out_path
