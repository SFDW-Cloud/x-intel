---
name: x-intel-research
description: >-
  Headless AI-native X.com (Twitter) intelligence & anti-bubble CN/JP dual-market viral radar workflow
  using x-intel MCP tools (powered by the native pure-HTTP xrev GraphQL engine + Guest-First quota saver + SQLite FTS5 KB).
  Use whenever the user asks to hunt viral topics outside filter bubbles, browse overseas developer communities for demo videos,
  inspect creator paid subscriber counts, perform account archeology / find first tweets, detect silicon-valley insider easter eggs,
  check CN/EN/JP cross-lingual information arbitrage for China & Japan accounts, discover unknown breakout pools,
  verify/renew X login cookie sessions, search X.com posts/creators, pull live global trending posts, mine full threads,
  sync watchlists, or export digests.
---

# X-Intel 静默后台 X.com 情报与六维反信息茧房雷达工作流（v1.3.0 · 31 工具版）

在**全程无界面、静默后台（Headless）**模式下使用 `x-intel_collector` 的 **31 个 MCP 工具**（及同构 CLI `python -m x_intel`）完成全维度信息检索、Guest-First 自动省流防限流、海外垂直社群一手 Demo 寻宝、大 V 付费真粉透视、账号首推考古、登录态自动续期保活，以及**中国区（简中）+ 日本区（日推）双账号跨语种选题套利**。

## 零、 全局出稿铁律（中/日双账号强制执行）
- **一律溯源并直接带上最上游一手原帖链接**：凡是可以带原帖的、或带上原帖（Quote 引用最上游一手官方/原作者原帖）效果更好的选题，**必须查出最上游一手原帖链接（`upstream_original_url`）并直接 Quote 或附在成稿末尾**，严禁引用二道搬运号！

## 一、 六维反信息茧房 × 中日双区爆款选题狩猎
- **六维破圈爆款雷达**：`x_radar_scan`（同时执行 ①零预设全网英/日/中高赞盲扫抓陌生黑马、②Quote 与内嵌链接逆向溯源抓一手风暴源 `upstream_original_url`、③全球实时热榜与突发新代号挖掘、④硅谷核心主创+中日顶流括号暗桩彩蛋显微镜、⑤中⇄英⇄日跨语种反洗稿蓝海饱和度检测、⑥**`community_demos` 零登录配额海外开发者社群纯演示视频/热门作品流**，内置 `insider_fresh_alerts` 核心源保底槽位及 `jp_account_top_picks` / `cn_account_top_picks` 双号精选）
- **海外垂直社群寻宝（群规 + 热门榜 + 纯视频动图流）**：`x_community_tweets`（传 `mode="media"` 专门只捞社群里带演示视频/截图的一手新工具；`mode="ranked"` 拉热门帖；`include_info=true` 免登录拿成员人数与发帖版规 `rules`，例如 Build in Public `1493446837214187523`）
- **未知野生流量池拓荒与晋升**：`x_discover_pools`（`action="list"|"probe"|"promote"|"dismiss"`）
- **中⇄英⇄日跨区时间差蓝海验真**：`x_arbitrage_check`
- **五大核心情报种子包**：`x_seed_packs`（含 `global_ai_insiders`、`cn_ai_benchmarks`、`jp_ai_benchmarks`、`blind_sweep_queries`、`global_ai_communities`）

## 二、 扒同行、验大 V 真假与账号首推考古（v1.3.0 新增，零配额损耗）
- **千条级历史高光爆款免登录深扒**：`x_user_timeline`（传 `tab="highlights", limit=100~1500, sort_by_likes=true`，已修复服务端 `sortByMostLiked` 吞游标断流问题，全程免登录 `guest_token` 秒换深翻 + 本地精准重排）
- **创作者真假变现力透视（查付费订阅真粉数）**：`x_creator_monetization`（或 `x_lookup_user` 传 `include_monetization=true`，免登录直查 `subscriber_count` 真实付费订户数、专属帖数与每万粉付费转化率）
- **账号考古与人生第一条推文挖掘机**：`x_account_archeology`（精确到毫秒查建号时间 `account_created_at_ms`，登录态时间窗极速狙击 + 免登录高光深翻双引擎挖出人生第一条推文 `earliest_tweet`，并自动鉴定清帖/改名买来的假老号）
- **免登录批量数字 ID 反查多用户**：`x_batch_users`（一次请求免登录批量反查几十上百个数字 `user_ids`）

## 三、 Guest-First 自动省流网关与登录态自动续命保活
- **Guest-First 自动省流路由（省 70% 登录号额度）**：18 个免登录满血接口（用户主页、高光深翻、推文详情、对话树、万字长文双通道阅读模式、全球热榜、社群、付费订户透视、批量反查）默认优先走免登录 `guest_token` 轮换通道（若遇受保护内容自动无缝回退登录态），并通过 `x_status` 的 `traffic_stats.auth_quota_saved_calls` 实时统计省下的登录配额。
- **实时 `Set-Cookie` 捕获、`403 CSRF` 自愈与在线探活续期**：`x_status`（`verify_online=true`）实时验证会话存活并将 Cookie 滚动续期至 ~365 天。

## 四、 全量检索与知识库工具（31 工具总览）
- **健康状态与配置管理**：`x_status`、`x_configure`
- **搜关键词 / 搜帖子**：`x_search`
- **搜博主 / 精确查人 / 批量反查 / 付费透视 / 账号考古**：`x_search_users`、`x_lookup_user`、`x_batch_users`、`x_creator_monetization`、`x_account_archeology`
- **拉博主分栏动态 / 千条高光爆款**：`x_user_timeline`
- **全球实时热榜 / 单帖 / 双通道万字长文 / 完整 Thread 评论区**：`x_trending`、`x_get_tweet`、`x_get_thread`
- **列表 / 公开社群（热门+媒体流+群规） / 个人书签 / 社交图谱 / 603 只读 GraphQL（含 422 缺参自愈）**：`x_list_tweets`、`x_community_tweets`、`x_bookmarks`、`x_home_timeline`、`x_followers`、`x_following`、`x_likes`、`x_notifications`、`x_explore`、`x_raw_query`
- **六维破圈雷达与跨区套利**：`x_radar_scan`、`x_discover_pools`、`x_arbitrage_check`、`x_seed_packs`
- **长期监控、本地 FTS5 知识库检索与研报导出**：`x_watchlist_manage`、`x_watchlist_sync`、`x_kb_search`、`x_kb_annotate`、`x_export_digest`
