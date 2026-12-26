"""X Blue Growth Lens & Hourly Impression Velocity Engine (fused into X-Intel).

Unifies `x-blue-growth` creator analytics with X-Intel's headless GraphQL & SQLite history:
1. Hourly / Per-Minute Impression Velocity (`views_per_hour`, `views_per_minute`) & 5-tier badges:
   `🌱 萌芽` (<18/h) -> `🍃 起风` (18-90/h) -> `🌊 涌浪` (90-480/h) -> `🔥 沸腾` (480-2400/h) -> `🌋 喷发` (>=2400/h),
   guarded by minimum-view thresholds (`[0, 0, 10, 50, 200]`) to avoid false spikes on 1-minute posts.
2. Real 2nd-Order Acceleration (`trend`: `📈 加速起飞` / `➡️ 匀速推进` / `📉 衰减回落`) computed from
   SQLite `tweet_metric_history` snapshots (`dv / dt` vs. lifetime `views_per_hour`).
3. `🎯 抢前排回复机会雷达` (`reply_radar`): scores fresh posts within `window_minutes` by velocity tier,
   early-mover freshness, reply-section openness (uncrowded front row), and creator reach.
4. Creator 0-100 Follower Quality Index (`quality_score`), 13-domain niche classifier, farm/mutual-follow
   detector, usual fermented median views (`usual_views_median`), bidirectional reply relationship
   dashboard (`回我 X / 我回 Y`), and Blue-V 500K / 5M 90-day impression target ETA tracker.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
import time
from typing import Any, Optional

TWITTER_EPOCH_MS = 1288834974657

FLOW_TIERS: list[dict[str, str]] = [
    {"key": "sprout", "emoji": "🌱", "name": "萌芽"},
    {"key": "breeze", "emoji": "🍃", "name": "起风"},
    {"key": "surge", "emoji": "🌊", "name": "涌浪"},
    {"key": "boil", "emoji": "🔥", "name": "沸腾"},
    {"key": "erupt", "emoji": "🌋", "name": "喷发"},
]
FLOW_ABS_THRESHOLDS = (18.0, 90.0, 480.0, 2400.0)       # views / hour
FLOW_REL_THRESHOLDS = (0.5, 2.0, 8.0, 30.0)             # views / hour / 1k followers
FLOW_MIN_VIEWS_FOR_TIER = (0, 0, 10, 50, 200)
FLOW_MIN_AGE_HOURS = 1.0 / 60.0                         # 1 minute
FLOW_MAX_AGE_HOURS = 720.0                              # 30 days

FOLLOW_LADDER = (
    500, 1000, 2000, 3000, 5000, 10_000, 20_000, 30_000,
    50_000, 100_000, 200_000, 300_000, 500_000, 1_000_000, 2_000_000,
)

DOMAINS: list[dict[str, Any]] = [
    {
        "key": "code",
        "name": "AI编程",
        "weight": 1.0,
        "kw": [
            "vibe coding", "vibecoding", "vibe coder", "cursor", "claude code", "codex",
            "copilot", "windsurf", "antigravity", "程序员", "开发者", "独立开发", "全栈",
            "前端", "后端", "coding", "developer", "software engineer", "ai engineer",
            "code", "coder", "programmer", "开源项目", "编程", "写代码", "github",
        ],
    },
    {
        "key": "agent",
        "name": "智能体",
        "weight": 1.0,
        "kw": [
            "agent", "智能体", "工作流", "workflow", "mcp", "skills", "skill",
            "自动化", "n8n", "dify", "coze", "langchain", "multi-agent",
        ],
    },
    {
        "key": "video",
        "name": "AI视频",
        "weight": 1.0,
        "kw": [
            "ai视频", "ai电影", "视频生成", "短视频", "可灵", "即梦", "sora", "veo",
            "runway", "kling", "seedance", "海螺", "剪辑", "影视", "视效", "分镜", "数字人",
        ],
    },
    {
        "key": "design",
        "name": "AI设计",
        "weight": 1.0,
        "kw": [
            "设计师", "设计", "midjourney", "生图", "绘画", "绘图", "插画", "视觉",
            "海报", "comfyui", "stable diffusion", "flux", "nano banana", "figma", "ui", "ux", "文生图",
        ],
    },
    {
        "key": "model",
        "name": "大模型",
        "weight": 1.0,
        "kw": [
            "大模型", "llm", "研究员", "算法", "模型评测", "论文", "本地模型", "强化学习",
            "research", "researcher", "机器学习", "deep learning", "transformer", "预训练", "微调", "ai研究",
        ],
    },
    {
        "key": "biz",
        "name": "出海变现",
        "weight": 1.0,
        "kw": [
            "出海", "变现", "副业", "赚钱", "赚美金", "美金", "saas", "增长黑客",
            "seo", "一人公司", "mrr", "arr", "创业", "startup", "indie", "build in public",
        ],
    },
    {
        "key": "tools",
        "name": "AI工具",
        "weight": 1.0,
        "fallback": True,
        "kw": ["ai工具", "工具实战", "工具分享", "效率工具", "提效", "薅羊毛", "白嫖", "实用技巧", "教程", "横评", "实测"],
    },
    {
        "key": "creator",
        "name": "自媒体",
        "weight": 1.0,
        "kw": ["自媒体", "涨粉", "运营", "内容创作", "蓝v", "公众号", "小红书", "抖音", "博主", "创作者", "newsletter", "youtube"],
    },
    {
        "key": "invest",
        "name": "投资",
        "weight": 1.0,
        "kw": ["美股", "a股", "港股", "股票", "投资", "投研", "基金", "量化", "期权", "财经", "宏观", "财报", "trading"],
    },
    {
        "key": "web3",
        "name": "Web3",
        "weight": 1.0,
        "kw": ["web3", "crypto", "btc", "比特币", "eth", "以太坊", "defi", "nft", "链上", "solana", "空投", "airdrop", "币圈", "meme"],
    },
    {
        "key": "product",
        "name": "产品",
        "weight": 0.8,
        "kw": ["产品经理", "产品", "pm", "product manager", "用户体验"],
    },
    {
        "key": "life",
        "name": "成长",
        "weight": 0.5,
        "fallback": True,
        "kw": ["学习", "成长", "读书", "随笔", "日常", "思考", "复盘", "记录", "认知", "长期主义"],
    },
    {
        "key": "ai",
        "name": "AI",
        "weight": 0.4,
        "fallback": True,
        "kw": ["ai", "aigc", "人工智能", "gpt", "chatgpt", "claude", "gemini", "deepseek", "grok", "openai", "anthropic"],
    },
]


def _compile_domain_patterns() -> list[dict[str, Any]]:
    compiled: list[dict[str, Any]] = []
    for d in DOMAINS:
        rxs = []
        for w in d["kw"]:
            low = w.lower()
            esc = re.escape(low)
            if all(ord(c) < 128 for c in low):
                rxs.append(re.compile(rf"(?<![a-z0-9]){esc}(?![a-z0-9])"))
            else:
                rxs.append(re.compile(esc))
        compiled.append({**d, "rxs": rxs})
    return compiled


_COMPILED_DOMAINS = _compile_domain_patterns()


def snowflake_timestamp_sec(tweet_id: str | int | None) -> Optional[float]:
    if tweet_id is None:
        return None
    s = str(tweet_id).strip()
    if not s.isdigit():
        return None
    val = int(s)
    if val < (1 << 22):
        return None
    return ((val >> 22) + TWITTER_EPOCH_MS) / 1000.0


def _parse_iso_ts(val: str | None) -> Optional[float]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def format_compact_rate(val: float) -> str:
    if val >= 10_000:
        return f"{val / 1000.0:.0f}k"
    if val >= 1000:
        s = f"{val / 1000.0:.1f}".rstrip("0").rstrip(".")
        return f"{s}k"
    if val >= 10:
        return str(round(val))
    if val >= 1:
        return f"{val:.1f}".rstrip("0").rstrip(".")
    return "<1"


def compute_usual_views_median(
    tweets: list[dict[str, Any]],
    *,
    exclude_tweet_id: str = "",
    now_ts: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Compute creator's usual baseline median views across fermented posts (aged 24h .. 90d)."""
    now = now_ts or time.time()
    vals: list[int] = []
    for t in tweets or []:
        tid = str(t.get("tweet_id") or "")
        if exclude_tweet_id and tid == exclude_tweet_id:
            continue
        if t.get("is_retweet") or t.get("is_reply"):
            continue
        m = t.get("metrics") or {}
        v = m.get("views")
        if not isinstance(v, (int, float)) or v < 1:
            continue
        ts = float(t.get("created_timestamp") or 0) or _parse_iso_ts(t.get("created_at")) or snowflake_timestamp_sec(tid)
        if not ts:
            continue
        age_h = (now - ts) / 3600.0
        if 24.0 <= age_h <= 2160.0:
            vals.append(int(v))

    if len(vals) < 3:
        return None
    vals.sort()
    mid = len(vals) // 2
    median = float(vals[mid]) if (len(vals) % 2 == 1) else (vals[mid - 1] + vals[mid]) / 2.0
    return {"median_views": round(median, 1), "sample_count": len(vals)}


def compute_history_trend(
    history: Optional[list[dict[str, Any]]],
    avg_views_per_hour: float,
    *,
    min_gap_sec: float = 120.0,
) -> Optional[dict[str, Any]]:
    """Compute 2nd-order real-time impression acceleration (`up` / `flat` / `down`) from SQLite snapshots."""
    if not history or len(history) < 2 or avg_views_per_hour <= 0:
        return None

    pts: list[tuple[float, int]] = []
    for row in history:
        v = row.get("views")
        ts = _parse_iso_ts(row.get("captured_at"))
        if isinstance(v, (int, float)) and v >= 0 and ts:
            pts.append((ts, int(v)))
    if len(pts) < 2:
        return None

    pts.sort(key=lambda x: x[0])
    last_ts, last_v = pts[-1]
    base: Optional[tuple[float, int]] = None
    for i in range(len(pts) - 2, -1, -1):
        if (last_ts - pts[i][0]) >= min_gap_sec:
            base = pts[i]
            break
    if not base:
        return None

    dv = last_v - base[1]
    dt_h = (last_ts - base[0]) / 3600.0
    if dv < 10 or dt_h <= 0:
        return None

    recent_rate = dv / dt_h
    ratio = recent_rate / avg_views_per_hour
    if ratio >= 1.3:
        direction, badge = "up", "📈 加速起飞"
    elif ratio <= 0.5:
        direction, badge = "down", "📉 衰减回落"
    else:
        direction, badge = "flat", "➡️ 匀速推进"

    return {
        "direction": direction,
        "badge": badge,
        "recent_views_per_hour": round(recent_rate, 1),
        "recent_views_per_minute": round(recent_rate / 60.0, 2),
        "accel_ratio": round(ratio, 2),
        "delta_views": dv,
        "window_minutes": round(dt_h * 60.0, 1),
    }


def compute_tweet_velocity(
    tweet: dict[str, Any],
    *,
    now_ts: Optional[float] = None,
    history: Optional[list[dict[str, Any]]] = None,
    usual_views_median: Optional[float] = None,
    radar_window_minutes: float = 180.0,
    radar_min_followers: int = 1000,
) -> dict[str, Any]:
    """Compute hourly/per-minute impression velocity, 5-tier flow badge, acceleration trend, and 🎯 reply radar."""
    now = now_ts or time.time()
    tid = str(tweet.get("tweet_id") or "")
    created_ts = (
        snowflake_timestamp_sec(tid)
        or float(tweet.get("created_timestamp") or 0)
        or _parse_iso_ts(tweet.get("created_at"))
        or 0.0
    )

    metrics = tweet.get("metrics") or {}
    raw_views = metrics.get("views")
    views = int(raw_views) if isinstance(raw_views, (int, float)) and raw_views is not None else None
    likes = int(metrics.get("likes") or 0)
    retweets = int(metrics.get("retweets") or 0)
    replies = int(metrics.get("replies") or 0)
    quotes = int(metrics.get("quotes") or 0)
    bookmarks = int(metrics.get("bookmarks") or 0)
    total_interactions = likes + retweets + replies + quotes + bookmarks
    followers = int(tweet.get("author_followers") or 0)

    if created_ts <= 0:
        return {
            "available": False,
            "reason": "missing_timestamp",
        }

    raw_age_sec = max(1.0, now - created_ts)
    age_minutes = round(raw_age_sec / 60.0, 2)
    age_hours_eff = max(FLOW_MIN_AGE_HOURS, raw_age_sec / 3600.0)
    age_hours = round(raw_age_sec / 3600.0, 3)

    interactions_per_hour = round(total_interactions / age_hours_eff, 2)
    er_pct = round((total_interactions / views) * 100.0, 2) if (views and views > 0) else None

    if views is None or views < 1:
        return {
            "available": False,
            "age_minutes": age_minutes,
            "age_hours": age_hours,
            "interactions_total": total_interactions,
            "interactions_per_hour": interactions_per_hour,
            "reason": "views_not_present",
        }

    vph = views / age_hours_eff
    vpm = vph / 60.0
    rel_vph = vph / max(followers / 1000.0, 1.0)

    # 5-tier classification (`🌱 萌芽` .. `🌋 喷发`) with minimum-view guard
    abs_idx = 0
    while abs_idx < len(FLOW_ABS_THRESHOLDS) and vph >= FLOW_ABS_THRESHOLDS[abs_idx]:
        abs_idx += 1
    while abs_idx > 0 and views < FLOW_MIN_VIEWS_FOR_TIER[abs_idx]:
        abs_idx -= 1

    rel_idx = 0
    while rel_idx < len(FLOW_REL_THRESHOLDS) and rel_vph >= FLOW_REL_THRESHOLDS[rel_idx]:
        rel_idx += 1
    while rel_idx > 0 and views < FLOW_MIN_VIEWS_FOR_TIER[rel_idx]:
        rel_idx -= 1

    tier_info = FLOW_TIERS[abs_idx]
    is_realtime = age_hours_eff <= 24.0
    is_archived = age_hours_eff > FLOW_MAX_AGE_HOURS

    pace_badge = (
        f"{tier_info['emoji']} {tier_info['name']} · "
        f"{format_compact_rate(vph)}/h ({format_compact_rate(vpm)}/分)"
    )

    trend = compute_history_trend(history, vph) if is_realtime else None
    vs_usual = round(views / usual_views_median, 2) if (usual_views_median and usual_views_median > 0) else None

    # 🎯 Reply Opportunity Radar (`x-blue-growth` front-row sniper logic)
    is_reply = bool(tweet.get("is_reply") or tweet.get("in_reply_to_tweet_id"))
    is_retweet = bool(tweet.get("is_retweet"))
    in_window = age_minutes <= radar_window_minutes and not is_reply and not is_retweet

    opp_score = 0
    why: list[str] = []
    if not is_reply and not is_retweet and age_hours_eff <= 24.0:
        # 1. Velocity tier weight (0..45)
        tier_pts = (0, 12, 26, 38, 45)[abs_idx]
        opp_score += tier_pts
        if abs_idx >= 2:
            why.append(f"{tier_info['emoji']}{tier_info['name']}流速 {format_compact_rate(vph)}/h")

        # 2. Freshness early-mover bonus (0..25)
        if age_minutes <= 30:
            opp_score += 25
            why.append(f"刚发 {round(age_minutes)} 分钟极早期")
        elif age_minutes <= 60:
            opp_score += 20
            why.append(f"发出 {round(age_minutes)} 分钟黄金期")
        elif age_minutes <= 180:
            opp_score += 12
            why.append(f"发出 {round(age_minutes / 60, 1)} 小时上升期")

        # 3. Front-row openness (fewer existing replies = higher visibility for your reply! 0..20)
        if replies <= 5:
            opp_score += 20
            why.append(f"仅 {replies} 条评论·前排空旷")
        elif replies <= 18:
            opp_score += 15
            why.append(f"评论 {replies} 条·前排易抢")
        elif replies <= 45:
            opp_score += 8
        else:
            opp_score -= 6

        # 4. Creator reach & relative breakout bonus (0..10+)
        if followers >= 50_000:
            opp_score += 10
            why.append("大V辐射强")
        elif followers >= 5_000:
            opp_score += 7
        elif rel_idx >= 3:
            opp_score += 8
            why.append("小号破圈黑马")

        if trend and trend["direction"] == "up":
            opp_score += 8
            why.append("📈瞬时加速起飞")

        opp_score = max(0, min(100, opp_score))

    radar_hot = bool(
        in_window
        and followers >= radar_min_followers
        and (abs_idx >= 2 or rel_idx >= 3 or (trend and trend["direction"] == "up"))
        and opp_score >= 55
    )

    return {
        "available": True,
        "views": views,
        "age_minutes": age_minutes,
        "age_hours": age_hours,
        "is_realtime_24h": is_realtime,
        "is_over_30d": is_archived,
        "views_per_hour": round(vph, 1),
        "views_per_minute": round(vpm, 2),
        "views_per_1k_followers_per_hour": round(rel_vph, 2),
        "interactions_total": total_interactions,
        "interactions_per_hour": interactions_per_hour,
        "engagement_rate_pct": er_pct,
        "tier_index": abs_idx,
        "tier_key": tier_info["key"],
        "tier_emoji": tier_info["emoji"],
        "tier_name": tier_info["name"],
        "relative_tier_index": rel_idx,
        "pace_badge": pace_badge,
        "vs_usual_multiplier": vs_usual,
        "trend": trend,
        "reply_radar": {
            "hot": radar_hot,
            "score": opp_score,
            "badge": "🎯 抢前排神评" if radar_hot else "",
            "why": why,
        },
    }


def detect_account_domains(bio: str, tweets: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """Classify account into `x-blue-growth`'s 13 creator domains using bio (3x weight) + tweet hits."""
    clean_bio = re.sub(r"https?://\S+|@\w+", " ", str(bio or "").lower())
    clean_bio = re.sub(r"ai\s+(?=[\u4e00-\u9fff])", "ai", clean_bio)

    bio_hits: dict[str, int] = {}
    for d in _COMPILED_DOMAINS:
        cnt = sum(1 for rx in d["rxs"] if rx.search(clean_bio))
        if cnt:
            bio_hits[d["key"]] = cnt

    tweet_hits: dict[str, int] = {}
    for tw in tweets or []:
        if tw.get("is_retweet"):
            continue
        txt = re.sub(r"https?://\S+|@\w+", " ", str(tw.get("text") or "").lower())
        txt = re.sub(r"ai\s+(?=[\u4e00-\u9fff])", "ai", txt)
        for d in _COMPILED_DOMAINS:
            if any(rx.search(txt) for rx in d["rxs"]):
                tweet_hits[d["key"]] = tweet_hits.get(d["key"], 0) + 1

    rows: list[dict[str, Any]] = []
    for idx, d in enumerate(_COMPILED_DOMAINS):
        k = d["key"]
        raw = min(bio_hits.get(k, 0), 2) * 3 + min(tweet_hits.get(k, 0), 6)
        score = round(raw * float(d["weight"]), 2)
        if score >= 3.0:
            rows.append({"key": k, "name": d["name"], "score": score, "fallback": bool(d.get("fallback")), "_idx": idx})

    specific = [r for r in rows if not r["fallback"]]
    chosen = specific if specific else rows
    chosen.sort(key=lambda r: (-r["score"], r["_idx"]))
    return [{"key": r["key"], "name": r["name"], "score": r["score"]} for r in chosen[:4]]


def compute_account_quality_card(
    profile: dict[str, Any],
    tweets: Optional[list[dict[str, Any]]] = None,
    *,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    """Compute `x-blue-growth` 0-100 Follower Quality Index, farm detection, domains, and usual views."""
    now = now_ts or time.time()
    followers = int(profile.get("followers_count") or 0)
    following = int(profile.get("following_count") or 0)
    total_tweets = int(profile.get("tweet_count") or 0)
    ratio = (followers / following) if following > 0 else float(followers)

    # 1. Follower/Following ratio (max 35)
    r_score = 35 if ratio >= 10 else (28 if ratio >= 3 else (20 if ratio >= 1 else (12 if ratio >= 0.5 else 5)))

    # 2. Account age (max 20)
    created_ts = _parse_iso_ts(profile.get("created_at"))
    days = ((now - created_ts) / 86400.0) if created_ts else None
    if days is None:
        a_score, age_note = 8, "未知"
    else:
        a_score = 20 if days >= 1825 else (15 if days >= 730 else (10 if days >= 365 else (6 if days >= 90 else 2)))
        age_note = f"{days / 365.25:.1f} 年" if days >= 365 else f"{max(1, round(days / 30.44))} 个月"

    # 3. Engagement rate across observed original tweets (max 30)
    sum_views = 0
    sum_inter = 0
    for tw in tweets or []:
        if tw.get("is_retweet"):
            continue
        m = tw.get("metrics") or {}
        v = m.get("views")
        if isinstance(v, (int, float)) and v > 0:
            sum_views += int(v)
            sum_inter += int(m.get("likes") or 0) + int(m.get("retweets") or 0) + int(m.get("replies") or 0) + int(m.get("quotes") or 0)

    er = (sum_inter / sum_views) if sum_views >= 2000 else None
    if er is None:
        e_score, er_note = 15, "样本不足(<2k浏览)"
    else:
        e_score = 30 if er >= 0.03 else (24 if er >= 0.01 else (16 if er >= 0.003 else (9 if er >= 0.001 else 3)))
        er_note = f"{er * 100.0:.2f}%"

    # 4. Content output volume (max 15)
    p_score = 15 if total_tweets >= 3000 else (11 if total_tweets >= 500 else (7 if total_tweets >= 100 else 3))

    # Mutual-follow farm penalty (-15)
    is_farm = bool(following >= 1000 and 0.8 < ratio < 1.25 and followers < 5000)
    score = max(0, min(100, r_score + a_score + e_score + p_score - (15 if is_farm else 0)))
    grade = "A" if score >= 80 else ("B" if score >= 60 else ("C" if score >= 40 else "D"))
    label = "优质" if score >= 80 else ("良好" if score >= 60 else ("一般" if score >= 40 else "存疑"))

    tags: list[str] = []
    domains = detect_account_domains(str(profile.get("description") or ""), tweets)
    for d in domains[:2]:
        tags.append(d["name"])
    if followers >= 10_000 and ratio >= 10:
        tags.append("大V")
    if is_farm:
        tags.append("⚠️疑似互粉号")
    if days is not None and 0 <= days < 90:
        tags.append("新号(<90天)")
    if er is not None:
        if er >= 0.03:
            tags.append("🔥高互动")
        elif er < 0.001 and followers >= 5000:
            tags.append("⚠️低活跃")
    if days is not None and days > 365 * 8:
        tags.append("老号(8年+)")

    usual = compute_usual_views_median(tweets or [], now_ts=now)
    next_follower_tier = next((x for x in FOLLOW_LADDER if x > followers), None)

    return {
        "score": score,
        "grade": grade,
        "label": label,
        "follower_following_ratio": round(ratio, 2),
        "suspected_mutual_follow_farm": is_farm,
        "engagement_rate_pct": round(er * 100.0, 2) if er is not None else None,
        "usual_views_median": usual["median_views"] if usual else None,
        "usual_views_sample_count": usual["sample_count"] if usual else 0,
        "domains": domains,
        "tags": tags,
        "next_follower_milestone": next_follower_tier,
        "followers_to_next_milestone": (next_follower_tier - followers) if next_follower_tier else None,
        "breakdown": [
            {"dimension": "粉丝关注比", "score": r_score, "max": 35, "note": f"{ratio:.1f}x"},
            {"dimension": "真实互动率", "score": e_score, "max": 30, "note": er_note},
            {"dimension": "账号年龄", "score": a_score, "max": 20, "note": age_note},
            {"dimension": "内容产出", "score": p_score, "max": 15, "note": f"{total_tweets:,} 条"},
        ],
    }


def compute_blue_v_progress(
    tweets: list[dict[str, Any]],
    *,
    target_impressions: int = 5_000_000,
    known_90d_impressions: Optional[int] = None,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    """Track daily & hourly impression pace and estimate ETA to X Blue-V 5M / 500K creator milestones."""
    now = now_ts or time.time()
    views_24h = 0
    views_7d = 0
    views_30d = 0
    views_90d_observed = 0
    posts_24h = 0
    posts_7d = 0
    posts_30d = 0
    active_hourly_sum = 0.0
    daily_buckets: dict[str, dict[str, int]] = {}

    for tw in tweets or []:
        if tw.get("is_retweet"):
            continue
        m = tw.get("metrics") or {}
        v = m.get("views")
        if not isinstance(v, (int, float)) or v <= 0:
            continue
        v_int = int(v)
        tid = str(tw.get("tweet_id") or "")
        ts = snowflake_timestamp_sec(tid) or float(tw.get("created_timestamp") or 0) or _parse_iso_ts(tw.get("created_at"))
        if not ts:
            continue
        age_d = (now - ts) / 86400.0
        if age_d < 0:
            age_d = 0.0
        day_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        b = daily_buckets.setdefault(day_str, {"views": 0, "posts": 0, "likes": 0})
        b["views"] += v_int
        b["posts"] += 1
        b["likes"] += int(m.get("likes") or 0)

        if age_d <= 1.0:
            views_24h += v_int
            posts_24h += 1
            age_h = max(FLOW_MIN_AGE_HOURS, (now - ts) / 3600.0)
            active_hourly_sum += v_int / age_h
        if age_d <= 7.0:
            views_7d += v_int
            posts_7d += 1
        if age_d <= 30.0:
            views_30d += v_int
            posts_30d += 1
        if age_d <= 90.0:
            views_90d_observed += v_int

    # Daily average pace estimation (prefer 7d pace if active, else 30d)
    if views_7d > 0:
        est_daily_pace = views_7d / 7.0
        pace_basis = "7d_average"
    elif views_30d > 0:
        est_daily_pace = views_30d / 30.0
        pace_basis = "30d_average"
    else:
        est_daily_pace = float(views_24h)
        pace_basis = "24h_snapshot"

    current_90d = known_90d_impressions if (known_90d_impressions is not None and known_90d_impressions >= 0) else views_90d_observed
    target = max(1, int(target_impressions or 5_000_000))
    remaining = max(0, target - current_90d)
    pct = round(min(100.0, (current_90d / target) * 100.0), 2)
    required_daily_for_90d = round(target / 90.0)
    eta_days = 0 if remaining == 0 else (int((remaining + est_daily_pace - 1) // est_daily_pace) if est_daily_pace > 0 else None)

    recent_days = [
        {"date_utc": k, **daily_buckets[k]}
        for k in sorted(daily_buckets.keys(), reverse=True)[:14]
    ]

    return {
        "target_impressions": target,
        "current_90d_impressions": current_90d,
        "is_exact_backend_90d": known_90d_impressions is not None,
        "progress_pct": pct,
        "remaining_impressions": remaining,
        "reached": remaining == 0,
        "required_daily_baseline_for_90d": required_daily_for_90d,
        "estimated_current_daily_pace": round(est_daily_pace),
        "pace_basis": pace_basis,
        "eta_days_at_current_pace": eta_days,
        "live_active_24h_views_per_hour": round(active_hourly_sum, 1),
        "window_totals": {
            "last_24h": {"views": views_24h, "posts": posts_24h},
            "last_7d": {"views": views_7d, "posts": posts_7d},
            "last_30d": {"views": views_30d, "posts": posts_30d},
            "observed_90d_sample": {"views": views_90d_observed, "posts_sampled": len(tweets or [])},
        },
        "recent_daily_breakdown": recent_days,
    }


def summarize_bidirectional_interactions(
    account_username: str,
    *,
    inbound_replies: list[dict[str, Any]],
    outbound_replies: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build `x-blue-growth` Bidirectional Interaction Dashboard (`回我 X / 我回 Y`)."""
    me = account_username.strip().lstrip("@").lower()
    peers: dict[str, dict[str, Any]] = {}

    for r in inbound_replies or []:
        u = str(r.get("author_username") or "").strip()
        low = u.lower()
        if not low or low == me:
            continue
        rec = peers.setdefault(
            low,
            {
                "username": u,
                "display_name": str(r.get("author_name") or u),
                "followers_count": int(r.get("author_followers") or 0),
                "verified": bool(r.get("author_verified")),
                "received_from_peer": 0,
                "sent_to_peer": 0,
                "last_interaction_at": "",
                "sample_reply": "",
            },
        )
        rec["received_from_peer"] += 1
        rec["followers_count"] = max(rec["followers_count"], int(r.get("author_followers") or 0))
        ca = str(r.get("created_at") or "")
        if ca >= rec["last_interaction_at"]:
            rec["last_interaction_at"] = ca
            rec["sample_reply"] = str(r.get("text") or "")[:120]

    for s in outbound_replies or []:
        target_u = str(s.get("in_reply_to_username") or "").strip()
        low = target_u.lower()
        if not low or low == me:
            continue
        rec = peers.setdefault(
            low,
            {
                "username": target_u,
                "display_name": target_u,
                "followers_count": 0,
                "verified": False,
                "received_from_peer": 0,
                "sent_to_peer": 0,
                "last_interaction_at": "",
                "sample_reply": "",
            },
        )
        rec["sent_to_peer"] += 1
        ca = str(s.get("created_at") or "")
        if ca > rec["last_interaction_at"]:
            rec["last_interaction_at"] = ca

    all_peers = list(peers.values())
    for p in all_peers:
        p["badge"] = f"回我 {p['received_from_peer']} · 我回 {p['sent_to_peer']}"
        if p["received_from_peer"] > 0 and p["sent_to_peer"] > 0:
            p["relationship"] = "mutual"
        elif p["received_from_peer"] > 0:
            p["relationship"] = "inbound_only"
        else:
            p["relationship"] = "outbound_only"

    mutual = sorted(
        [p for p in all_peers if p["relationship"] == "mutual"],
        key=lambda x: (x["received_from_peer"] + x["sent_to_peer"], x["followers_count"]),
        reverse=True,
    )
    inbound_only = sorted(
        [p for p in all_peers if p["relationship"] == "inbound_only"],
        key=lambda x: (x["received_from_peer"], x["followers_count"]),
        reverse=True,
    )
    outbound_only = sorted(
        [p for p in all_peers if p["relationship"] == "outbound_only"],
        key=lambda x: x["sent_to_peer"],
        reverse=True,
    )

    return {
        "account": account_username.lstrip("@"),
        "total_inbound_replies_sampled": sum(p["received_from_peer"] for p in all_peers),
        "total_outbound_replies_sampled": sum(p["sent_to_peer"] for p in all_peers),
        "unique_peers_count": len(all_peers),
        "mutual_count": len(mutual),
        "inbound_only_count": len(inbound_only),
        "outbound_unreciprocated_count": len(outbound_only),
        "mutual_peers": mutual[:25],
        "top_inbound_supporters": inbound_only[:25],
        "outbound_unreciprocated": outbound_only[:25],
    }
