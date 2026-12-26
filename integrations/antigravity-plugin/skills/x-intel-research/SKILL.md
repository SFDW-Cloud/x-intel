---
name: x-intel-research
description: >-
  Headless AI-native X.com (Twitter) intelligence, hourly impression velocity & 🎯 front-row reply radar,
  Blue-V 5M growth cockpit, and anti-bubble CN/JP dual-market viral radar workflow using x-intel MCP tools
  (powered by native pure-HTTP xrev GraphQL + pure-Python 0.006ms txid + Guest TickerPostsQuery + SQLite FTS5 KB).
  Use whenever the user asks to inspect hourly/per-minute impression velocity, hunt 🎯 front-row reply opportunities,
  track Blue-V 500K/5M creator monetization progress & bidirectional reply relationships, hunt viral topics outside
  filter bubbles, browse overseas developer communities, inspect creator paid subscribers, perform account archeology,
  check CN/EN/JP arbitrage, search X posts/creators/lists without burning cookie quota, or export digests.
---

# X-Intel 静默后台 X.com 情报、蓝 V 流速增长台与六维破圈雷达（v1.4.0 · 34 工具版）

在**全程无界面、静默后台（Headless）**模式下使用 `x-intel_collector` 的 **34 个 MCP 工具**（及同构 CLI `python -m x_intel`）完成全维度信息检索、**每条推文原生每小时/每分钟曝光流速与五档热度**、**🎯 抢前排神评机会雷达**、**蓝 V 5M 曝光进度与双向互动透视**、**纯 Python `0.006ms` 免浏览器离线 `txid` 签名**、**免登录 `TickerPostsQuery` 搜人/搜列表**，以及**中国区（简中）+ 日本区（日推）双账号跨语种选题套利**。

## 零、 全局出稿铁律（中/日双账号强制执行）
- **一律溯源并直接带上最上游一手原帖链接**：凡是可以带原帖的、或带上原帖（Quote 引用最上游一手官方/原作者原帖）效果更好的选题，**必须查出最上游一手原帖链接（`upstream_original_url`）并直接 Quote 或附在成稿末尾**，严禁引用二道搬运号！

## 一、 蓝 V 流量增长台（融合 `x-blue-growth` 核心模型 · 原生后台化）
- **全工具原生携带每小时曝光流速（`tweet.velocity`）**：所有推文默认自动附带 `views_per_hour`（每小时曝光）、`views_per_minute`（每分钟曝光）、五档流速徽标 `pace_badge`（`🌱萌芽` <18/h → `🍃起风` 18-90/h → `🌊涌浪` 90-480/h → `🔥沸腾` 480-2400/h → `🌋喷发` ≥2400/h）、SQLite 多次快照真实二阶加速度 `trend`（`📈 加速起飞` / `➡️ 匀速推进` / `📉 衰减回落`）以及相对该博主平时发酵中位曝光的倍数 `vs_usual_multiplier`。
- **🎯 抢前排神评与起飞热帖雷达**：`x_reply_radar`（免登录并发扫描简中/日推/硅谷种子包、公开社群或全球热榜刚发出的新帖，综合流速档位、发帖新鲜度与评论区空旷度输出 0-100 抢前排收益分）
- **📊 蓝 V 增长驾驶舱（四合一看板）**：`x_growth_cockpit`（输入任意 `@username`，一键输出 ①每小时曝光最高爆帖复盘榜、②蓝 V 500K / 5M 创作者收益曝光进度与预计达标天数 `eta_days`、③0-100 粉丝质量指数名片 + 13 大赛道识别 + 疑似互粉号鉴定、④`回我 X · 我回 Y` 双向互动关系透视 Dashboard）

## 二、 六维反信息茧房 × 中日双区爆款选题狩猎
- **六维破圈爆款雷达**：`x_radar_scan`（①零预设盲扫抓陌生黑马、②Quote 逆向溯源抓一手源 `upstream_original_url`、③全球实时热榜与突发新代号、④硅谷主创+中日顶流括号暗桩显微镜、⑤中⇄英⇄日跨语种蓝海饱和度、⑥`community_demos` 零登录配额海外开发者社群演示视频流）
- **海外垂直社群寻宝 / 野生流量池拓荒 / 跨区蓝海验真 / 种子包**：`x_community_tweets`、`x_discover_pools`、`x_arbitrage_check`、`x_seed_packs`

## 三、 最新逆向内核：纯 Python `0.006ms` 签名 + 免登录 `TickerPostsQuery` 搜索面
- **纯 Python `0.006ms` `PyTxIdEngine`**：无需 Node.js 与 Chrome 进程即可在 Python 内零延迟生成与官方 `ca0cb9d7eb5e3.js` SHA-256 逐字节全等的 `x-client-transaction-id`（Node daemon 保留做双保险 fallback）。
- **免登录分页搜博主 & 搜公开行业列表**：`x_search_users` 与新增的 **`x_search_lists`** 在免登录（及 Guest-First 省流模式）下直连唯一开放的搜索管道 `TickerPostsQuery`（`product="People"|"Lists"`），支持 `Bottom` 游标连续翻页且 0 消耗登录号额度！
- **千条高光深扒 / 付费真粉透视 / 账号首推考古 / 批量反查**：`x_user_timeline`（`tab="highlights"`）、`x_creator_monetization`、`x_account_archeology`、`x_batch_users`

## 四、 全量 34 个 MCP 工具总览
- **健康配置（2）**：`x_status`、`x_configure`
- **推文与列表搜索（4）**：`x_search`、`x_search_users`（免登录可翻页）、`x_search_lists`（免登录可翻页）、`x_list_tweets`
- **博主画像、批量反查、付费变现与首推考古（4）**：`x_lookup_user`、`x_batch_users`、`x_creator_monetization`、`x_account_archeology`
- **蓝 V 流速增长台（2）**：`x_reply_radar`、`x_growth_cockpit`
- **时间线、热榜、单帖双通道万字长文、Thread 与公开社群（5）**：`x_user_timeline`、`x_trending`、`x_get_tweet`、`x_get_thread`、`x_community_tweets`
- **个人流、书签、社交图谱与 603 只读 GraphQL 直通车（7）**：`x_bookmarks`、`x_home_timeline`、`x_followers`、`x_following`、`x_likes`、`x_notifications`、`x_explore`、`x_raw_query`
- **六维破圈雷达与跨区套利（4）**：`x_radar_scan`、`x_discover_pools`、`x_arbitrage_check`、`x_seed_packs`
- **长期监控、本地 FTS5 知识库与研报导出（5）**：`x_watchlist_manage`、`x_watchlist_sync`、`x_kb_search`、`x_kb_annotate`、`x_export_digest`
