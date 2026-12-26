# X-Intel

**X-Intel** 是专为 **AI Agent 与开发者** 打造的**无界面静默后台（Headless）X.com (Twitter) 信息搜索、情报采集与本地 SQLite FTS5 知识库总控引擎**。

传统 X 数据获取往往面临官方 API 昂贵、浏览器爬虫弹窗占资源且易触发前端水合阻塞、第三方公共接口频繁 500/503 限流以及**静态关注名单导致严重信息茧房**等痛点。X-Intel (`v1.4.0`) 内置了基于 **X 2026 Web 原生纯 HTTP GraphQL 协议** 的自包含极速引擎（`x_graphql` + **纯 Python `0.07ms` 免浏览器离线 `txid` 签名** + **Guest-First 自动省流网关**）、**每小时/每分钟曝光流速与蓝 V 增长驾驶舱（含 🎯 抢前排神评雷达 & 双向互动看板）**、**六维反信息茧房全网破圈雷达** 与 **6 大可插拔数据源智能路由**，在**不弹窗、不抢占桌面焦点、免配置 API Key 即可开箱运行**的前提下，通过标准 **Model Context Protocol (MCP · 双通道 `Stdio` + `Streamable HTTP`)**、**纯 JSON CLI** 与 **REST OpenAPI**，将全部 **34 个模块化情报与增长工具** 与 **4 个结构化状态资源** 完整开放给本机及云端所有主流 AI 客户端。

- **作者 X (Twitter)**：[@zhanx888](https://x.com/zhanx888)
- **作者 Telegram**：[@zhanx888](https://t.me/zhanx888)
- **Telegram 频道**：[点击订阅频道](https://t.me/+qy1p4ZKVVv5kMTI1)（https://t.me/+qy1p4ZKVVv5kMTI1）
- **Telegram 交流群**：[点击加入交流群](https://t.me/+lHmFwetfHvkzMDE1)（https://t.me/+lHmFwetfHvkzMDE1）

---

## 核心特性概览

- **纯 HTTP 原生 GraphQL 免 Key 开箱即用（自带 `429` 秒换 `guest_token` 无限续航 + 免登录 `TickerPostsQuery` 搜人/搜列表）**：内置仅 ~320KB 的自包含 862 个 GraphQL 操作字典（完整开放全部 603 个只读 Query）；当免登录连续高频请求触发单 `guest_token` 的 `429` 限流时，底层零等待自动申请新 `guest_token` 原地满血续航。**无需 API Key、无需账号 Cookie、无需启动浏览器渲染页面**，克隆仓库即可秒级查询单帖详情、双通道万字 X Article 长文、完整对话线程与精选高赞评论、博主完整画像、**免登录原生分页搜博主（`People`）与搜公开行业列表（`Lists`）**、**纯数字 `user_id` 批量反查**、**大 V 真实付费订阅真粉数透视**、**账号建号首推考古**、**千条精选高光深翻**、**全球实时热榜**及**公开社群演示视频流**。
- **原生每小时曝光流速、🎯 抢前排神评雷达与蓝 V 5M 增长驾驶舱**：所有工具返回的每条推文均自动附带 `velocity` 指标（**每小时曝光 `views_per_hour`**、**每分钟曝光 `views_per_minute`**、`🌱萌芽~🌋喷发` 五档热度徽标、基于 SQLite 历史快照的二阶瞬时加速度 `📈加速起飞` 及相对作者日常发酵中位曝光的爆发倍数）；内置 `x_reply_radar` 主动扫描刚发出的高流速低评论热帖抢占前排，内置 `x_growth_cockpit` 一键输出 500K/5M 曝光达标进度预测、0-100 粉丝质量指数名片与 `回我 X · 我回 Y` 双向互动看板。
- **纯 Python `0.07ms` 离线 `txid` 签名 + Guest-First 省流网关 + 多号池 365 天滚动保活**：完整还原 X 2026 `x-client-transaction-id` 纯 Python 算法（无需启动 Node 或无头浏览器，与官方 JS 逐字节 SHA-256 对拍一致）；开启 **Guest-First 自动省流路由**（19 个公开读操作自动优先走免登录通道，节省 ~70% 登录号配额），支持多账号 `cookie_pool` 429 自动冷却切号、`Set-Cookie` 365 天滚动续期与 `403 CSRF` 自愈。
- **6 大可插拔数据源智能降级（`auto`）**：统一编排 `x_graphql`（内置纯 HTTP 主力）、`x_api`（官方 API v2）、`twitterapi_io`、`apify`、`browser`（Playwright 静默无头兜底）与 `public`（Bing RSS + FxTwitter/oEmbed 水合兜底），自动识别 Windows / 环境变量代理并透明降级。
- **本地 SQLite + FTS5 中英文混合知识库**：采集到的所有推文与博主画像自动按 `tweet_id` 去重落盘，记录点赞/转发/浏览量变化曲线，支持毫秒级中英文混合全文检索、自定义标签与研究笔记沉淀、Watchlist 定时监控增量同步，以及一键导出 Markdown 情报简报（可选接入任意 OpenAI 兼容模型自动生成中文研报摘要）。
- **全生态多 Agent 客户端兼容（17 款主流 AI 客户端 + 远程工作流）**：同时提供 **Stdio MCP**、**Streamable HTTP MCP (`/mcp`)**、**CLI (`--json`)** 与 **FastAPI OpenAPI (`/docs`)**，内置一键检测与无损配置写入器（修改前自动备份原配置）。

---

## 快速开始（1 分钟开箱即用）

环境要求：**Python 3.10+**（纯 Python 开箱即跑，已内置零浏览器依赖的 `PyTxIdEngine` 离线签名引擎）。

### 1. 克隆仓库并安装依赖

```bash
git clone https://github.com/SFDW-Cloud/x-intel.git
cd x-intel
pip install -r requirements.txt
# 可选：注册全局 `xintel` 与 `xintel-mcp` 命令
pip install -e .
```

### 2. 免配置直接实测（Windows 可直接用 `.\xintel.cmd`，macOS/Linux 可用 `./xintel.sh`）

```bash
# 查看 6 大数据源健康状态、自动识别的系统代理与本地库统计
python -m x_intel status

# 免登录拉取博主档案 + 最新原创推文 / 历史最高赞爆款 / 精选高光千条深度翻页
python -m x_intel user zhanx888 --limit 10
python -m x_intel user zhanx888 --sort-by-likes --limit 10
python -m x_intel user elonmusk --tab highlights --limit 120 --sort-by-likes

# 免登录查大 V 真实付费订阅粉丝人数 / 账号建号首推考古 / 批量数字 ID 反查
python -m x_intel monetization elonmusk --json
python -m x_intel archeology jack --json
python -m x_intel batch-users 12,44196397,1605 --json

# 免登录逛海外开发者社群（查看人数与版规 + 专门只捞带演示视频/截图的新作品）
python -m x_intel community 1493446837214187523 --mode media --limit 15

# 免登录用纯数字 User ID 反查博主完整档案
python -m x_intel lookup-user 4398626122 --json

# 免登录获取 X 当下全球实时热榜爆款推文
python -m x_intel trending --limit 10

# 免登录深挖推文完整连载 Thread + 高赞评论区，并导出 Markdown 归档
python -m x_intel thread https://x.com/jack/status/20 --export

# 免登录扫描对标大 V 刚发出的高每小时曝光热帖（🎯 抢前排神评雷达）
python -m x_intel reply-radar --seed-pack cn_ai_benchmarks --limit 10

# 免登录运行蓝 V 增长驾驶舱（每小时流速复盘 + 5M 曝光进度 + 0-100 质量名片 + 双向互动透视）
python -m x_intel growth-cockpit zhanx888 --target 5000000

# 免登录搜领域博主（TickerPostsQuery People）与公开行业列表（Lists）
python -m x_intel search-users "AI" --limit 10
python -m x_intel search-lists "AI" --limit 10

# 搜索关键词帖子
python -m x_intel search "AI agent" --limit 10

# 在本地 SQLite FTS5 知识库中全文检索已收集内容
python -m x_intel kb "agent" --sort likes --limit 20
```

---

## 多 Agent 软件客户端一键接入（支持 17 款主流 AI 客户端 + HTTP 工作流）

X-Intel 采用标准 **Model Context Protocol (MCP)** 双传输通道设计，内置 `install-mcp` 工具可自动扫描本机已安装的 AI 软件，自适应不同客户端的专属配置结构（包括标准 `mcpServers` JSON、VS Code `servers`、ZCode 嵌套 `mcp.servers`、OpenCode `type: "local"` 以及 OpenAI Codex `config.toml`），在写入前自动备份原配置文件：

| 类别 | 支持一键配置接入的 AI 客户端与平台 |
| :--- | :--- |
| **桌面 AI IDE / 编辑器** | `Antigravity`、`Cursor`、`Windsurf`、`VS Code (GitHub Copilot MCP)`、`Trae`、`Qoder`、`Kiro`、`ZCode` |
| **终端 AI Agent CLI** | `Claude Code`、`OpenAI Codex`、`Gemini CLI`、`OpenCode` |
| **桌面客户端与独立插件** | `Claude Desktop`、`WorkBuddy`、`Cherry Studio`、`Cline`、`Roo Code` |
| **远程与自动化工作流（Streamable HTTP）** | `Dify`、`n8n`、`LangGraph`、`OpenAI Agents SDK`、`FastMCP Client`（连接 `http://127.0.0.1:18765/mcp`） |

```bash
# 1. 扫描本机已安装的 AI 客户端
python -m x_intel install-mcp --client detect

# 2. 预览所有主流客户端的配置片段
python -m x_intel install-mcp --client all

# 3. 一键无损写入指定客户端（自动备份原文件，绝不覆盖其他 MCP 服务）：
python -m x_intel install-mcp --client antigravity --write
python -m x_intel install-mcp --client cursor --write
python -m x_intel install-mcp --client claude-desktop --write
python -m x_intel install-mcp --client claude-code --write
python -m x_intel install-mcp --client windsurf --write
python -m x_intel install-mcp --client codex --write
python -m x_intel install-mcp --client vscode --write

# 4. 启动后台 Streamable HTTP MCP 网关 + REST OpenAPI 服务（默认 127.0.0.1:18765）
python -m x_intel serve --host 127.0.0.1 --port 18765
```

*(注：仓库 `integrations/antigravity-plugin/` 目录同时附带了开箱即用的插件包与 `x-intel-research` 技能文件。)*

---

## 全部 34 个模块化 MCP 工具与 4 个资源逐一详解

### 零、蓝 V 流量增长台、每小时曝光流速与六维反信息茧房雷达（6 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_reply_radar` | ✅ | **🎯 蓝 V 抢前排神评与实时每小时曝光流速雷达（v1.4.0 新增）**：免登录并发扫描对标大 V / 种子包 / 公开社群 / 全球热榜刚发出的新帖，实时计算**每小时曝光（`views_per_hour`）**、**每分钟曝光（`views_per_minute`）**、五档热度（`🌱萌芽 / 🍃起风 / 🌊涌浪 / 🔥沸腾 / 🌋喷发`）、SQLite 二阶瞬时加速度（`📈加速起飞`）与评论区前排空旷度，按 0~100 抢前排收益分排序输出当下最值得抢评的起飞热帖。 |
| `x_growth_cockpit` | ✅ | **📊 蓝 V 增长驾驶舱（v1.4.0 四合一看板）**：对任意账号一键输出 ① 每小时曝光流速最高爆帖复盘榜（含相对日常发酵中位曝光倍数）、② 蓝 V 创作者收益 500K / 5M 曝光达标进度、日均流速与预计达标天数（`eta_days`）、③ 0~100 粉丝质量指数名片（13 大赛道识别 + 疑似互粉号排雷）、④ `回我 X · 我回 Y` 双向互动关系透视 Dashboard。 |
| `x_radar_scan` | ✅（有兜底） | **六维反信息茧房爆款狩猎雷达**：同时执行 ① 零预设全网英/日/中高赞盲扫（抓关注名单外的野生黑马流量池）、② Quote 引用逆向溯源与高撬动比新流量池自动入库、③ 全球实时热榜与突发新模型代号挖掘、④ 硅谷核心主创+中日顶流括号暗桩彩蛋显微镜（抓 `(reset button)` 等剧透与免费额度/GitHub 首发）、⑤ 中⇄英⇄日跨区搬运饱和度检测、⑥ **零登录配额海外开发者社群（如 Build in Public）纯演示视频/热门新工具流**，直接输出中国号与日本号双语 Quote 切入方案（自动溯源最上游一手原帖链接 `upstream_original_url`）。 |
| `x_discover_pools` | ✅（有兜底） | **未知野生流量池拓荒与晋升**：列出所有在固定名单外自动发现的高粉丝撬动比黑马账号（`list`）、按语种发起纯陌生人破圈探针（`probe`）、或一键将黑马转正加入长期 Watchlist（`promote` / `dismiss`）。 |
| `x_arbitrage_check` | 需搜索源 | **中⇄英⇄日跨语种信息差蓝海验真器**：输入任意海外原帖 URL/ID 或新工具/新梗词，实时对比简中（`lang:zh`）与日推（`lang:ja`）的已有搬运帖与最高赞竞争态势，输出 0~100 蓝海指数与双号差异化打法。 |
| `x_seed_packs` | ✅ | **五大精选情报种子包**：查看或一键挂载硅谷一手源、中国顶流、日本顶流、盲扫探针及海外开发者社群种子包进入监控清单。 |

### 一、全局状态、动态配置与多号池管理（2 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_status` | ✅ | 一次性获取 6 大数据源就绪状态、Cookie 号池规模、系统代理连通配置、SQLite 知识库统计（总推文、博主、热门标签）与最近采集运行日志。 |
| `x_configure` | ✅ | 运行时热更新配置并立即生效：支持切换默认数据源、设置代理、填入 `x_bearer_token` / `twitterapi_io_key` / `apify_token`、注入单号 `x_auth_token` + `x_ct0` 或配置多账号 `cookie_pool` 号池。 |

### 二、关键词高级搜索与推文深挖（3 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_search` | ✅（有兜底） | **高级语法搜索推文**：支持任意中英文关键词、布尔语法、限定多个博主（`from_users`）、话题标签（`hashtags`）、最低点赞/转发/回复阈值、语言（`lang`）、起止日期（`since`/`until`）、仅外链/仅媒体过滤以及 `top`（最热）/ `latest`（最新）排序，自动去重入库。 |
| `x_get_tweet` | ✅ | **单条推文 / 万字 X Article 抓取**：输入推文 URL 或纯数字 Tweet ID，纯 HTTP 秒级提取完整正文、X Article 专栏全文、作者信息、点赞/转发/回复/收藏/浏览量、4K 最高码率 MP4 视频与高清原图直链、展开外链、引用推文（Quote）及 Community Notes。 |
| `x_get_thread` | ✅ | **完整长贴连载（Thread）+ 高赞评论区深挖**：输入任意推文 URL 或数字 ID，自动按时间正序串起同作者的完整 Thread 连载，并按点赞热度提取评论区高赞回复，支持 `export_markdown=true` 一键落盘归档。 |

### 三、博主检索、付费真粉透视、账号考古、分栏时间线与社交关系（8 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_lookup_user` | ✅ | **账号与纯数字 User ID 双向精确查询**：支持传入 `@username`、主页链接或**纯数字 `user_id`（如 `4398626122`）**，免登录秒级返回完整资料，可选 `include_monetization=true` 同步透视付费订阅粉丝数。 |
| `x_batch_users` | ✅ | **免登录批量数字 User ID 反查（v1.3.0 新增）**：单次请求免登录批量反查多达百个纯数字 `user_ids` 的博主账号档案（零采集号配额消耗）。 |
| `x_creator_monetization` | ✅ | **创作者真假变现力透视（v1.3.0 新增）**：免登录直接查出任意大 V 拥有多少**真实掏钱的付费订阅粉丝（`subscriber_count`）**、付费专属帖数与每万粉付费转化率，一眼识别刷数据水号与真赚钱大佬。 |
| `x_account_archeology` | ✅（登录更准） | **账号考古与人生第一条推文挖掘机（v1.3.0 新增）**：精确到毫秒提取建号时间，结合登录态建号时间窗极速狙击与免登录高光触底深翻双引擎，秒级挖出博主人生第一条推文并自动鉴定清帖/买来改名的假老号。 |
| `x_search_users` | ✅ | **免登录原生分页搜博主（v1.4.0 突破）**：免登录态直连 `TickerPostsQuery(product='People')` 原生分页搜索并自动并发补全粉丝计数（0 登录配额损耗）；登录态并发融合 `People` + `Typeahead` 实时联想。 |
| `x_user_timeline` | ✅ | **博主多维分栏时间线（v1.3.0 千条免登录深翻加固）**：支持 `tab` 切换 `tweets`、`originals`、`highlights`（**已修复服务端 `sortByMostLiked` 吞游标问题，免登录零配额支持一口气深翻 1,000+ 条历史高光爆款并在本地按热度重排**）、`articles`、`photos`、`videos`。 |
| `x_followers` | 需 Cookie | 拉取指定博主的粉丝列表（返回结构化 `users[]` 画像数组与下一页分页 `cursors`，自动存入本地博主库）。 |
| `x_following` | 需 Cookie | 拉取指定博主的关注列表（返回结构化 `users[]` 画像数组与下一页分页 `cursors`，自动存入本地博主库）。 |

### 四、全球实时热榜、列表（Lists）与公开社群（Communities）（5 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_trending` | ✅ | **免登录全球实时热榜**：直连 `GlobalTrending*LoggedOut` 原生接口，无需登录即可一键拉取 X 当下全球实时热议爆款推文（附实时每小时曝光流速）并自动打标入库。 |
| `x_explore` | 需 Cookie | 获取登录账号的个性化 Explore 探索页趋势与推荐流。 |
| `x_search_lists` | ✅ | **免登录全网公开行业列表搜索（v1.4.0 新增）**：直连 `TickerPostsQuery(product='Lists')` 免登录连续翻页搜索高价值 X 列表，返回成员数、关注人数、创建者与直达链接并按订户数排序。 |
| `x_list_tweets` | 需 Cookie/API | 输入 X List 链接或纯数字 List ID，拉取行业精选列表的最新推文流并自动归档。 |
| `x_community_tweets` | ✅ | **免登录公开社群深度寻宝（v1.3.0 升级）**：同步提取社群人数、主题与发帖版规（`rules`），支持切换 `mode="media"`（专门只捞带演示视频/动图的一手新工具）、`"ranked"`（社群热门排行流）与 `"latest"`（最新流）。 |

### 五、个人时间线、书签收藏、点赞、通知与通用底层查询（5 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_home_timeline` | 需 Cookie | 拉取当前账号首页时间线，支持 `mode="for_you"`（算法推荐流）与 `mode="following"`（纯关注时间流）及 `cursor` 分页。 |
| `x_bookmarks` | 需 Cookie | **个人收藏夹同步与全文搜索**：拉取账号在 X 上收藏的书签推文，或通过 `query` 直接在个人书签内搜索特定关键词并同步至本地知识库。 |
| `x_likes` | 需 Cookie | 按纯数字 `user_id` 或 `@username` 查询用户点赞过的推文列表。 |
| `x_notifications` | 需 Cookie | 拉取账号通知时间线，支持 `All`（全部）、`Verified`（认证互动）、`Mentions`（提及我的）。 |
| `x_raw_query` | 视操作而定 | **603 个原生只读 GraphQL 操作直通车**：指定内置字典中的任意 `query` 名称与业务变量，自动补齐全部 `__relay_internal__pv__*` 校验开关，并在底层硬件级拦截一切 `mutation` 写操作。 |

### 六、长期监控清单（Watchlist）、本地 FTS5 知识库与 AI 研报导出（5 个）
| 工具名称 | 免 Cookie | 功能详解 |
| :--- | :---: | :--- |
| `x_watchlist_manage` | ✅ | 持久化管理长期追踪目标：支持添加、列出、启停、删除指定**博主（`user`）**、**列表（`list`）**或**搜索词（`search`）**监控项，并绑定分类标签。 |
| `x_watchlist_sync` | ✅ | 一键批量（或指定单个 ID）增量同步所有启用的监控目标，自动去重入库并返回每项新增/更新统计（可配合定时任务全自动跑日报）。 |
| `x_kb_search` | ✅ | **零网络开销本地知识库检索**：基于 SQLite FTS5 + CJK 混合检索引擎，支持按中英文关键词、博主、自定义标签、最低点赞数、起止日期及相关性/热度/时间排序秒级查库。 |
| `x_kb_annotate` | ✅ | 为本地知识库中的重点推文追加自定义分类标签或 AI 研判笔记，持续构建结构化私人情报库。 |
| `x_export_digest` | ✅ | 按筛选条件将知识库推文聚合导出为排版清晰的 Markdown 情报简报文件（`data/exports/*.md`）；若配置了 OpenAI 兼容 LLM 接口，还可开启 `use_llm=true` 自动提炼中文核心趋势摘要。 |

### 七、4 个只读 MCP 结构化资源（Resources）
- `xintel://status`：数据源健康状态、代理配置与知识库实时统计快照。
- `xintel://watchlist`：当前持久化的全部博主 / List / 关键词监控清单。
- `xintel://recent-tweets`：本地知识库最新入库的 25 条推文快照。
- `xintel://discovered-pools`：反信息茧房引擎在固定名单外自动捕获的高撬动比野生流量池清单。

---

## 解锁全站搜索、多号池加速与协议热更新（可选）

1. **导入单号登录 Cookie（全程后台静默无弹窗）**：
   ```bash
   python -m x_intel import-cookies --auth-token "<你的auth_token>" --ct0 "<你的ct0>"
   # 或安装 playwright 后运行 `python -m x_intel browser-login` 登录一次自动提取保存
   ```
2. **配置多账号 Cookie 号池（突破单号 15 分钟窗口限额）**：
   在 `data/config.json`（或通过 MCP `x_configure`）中填入 `cookie_pool`，引擎将自动轮询并在单号遇到 `429` 时自动冷却切换：
   ```json
   {
     "cookie_pool": [
       {"label": "acc1", "auth_token": "...", "ct0": "..."},
       {"label": "acc2", "auth_token": "...", "ct0": "..."}
     ]
   }
   ```
3. **前端协议在线热更新**：当 X.com 前端发版更新 GraphQL `queryId` 时，无需重装，执行一行命令即可在线同步最新字典与签名种子：
   ```bash
   python -m x_intel refresh-ops
   ```

---

## 目录结构

```text
x-intel/
├── xintel.cmd / xintel.sh          # Windows / macOS / Linux 免安装跨平台启动脚本
├── pyproject.toml                  # 标准 Python 包定义（含 CLI 入口与内置静态资源打包规则）
├── requirements.txt                # 极简核心依赖清单（httpx / pydantic / fastapi / uvicorn）
├── .env.example                    # 环境变量配置模板
├── x_intel/
│   ├── graphql_client.py           # 内置 X 2026 纯 HTTP 异步 GraphQL 引擎（Guest-First 省流网关、多号池轮换与 365 天保活）
│   ├── txid_pure.py                # 纯 Python 0.07ms 零浏览器离线 x-client-transaction-id 签名引擎
│   ├── growth_lens.py              # 每小时/每分钟曝光流速、五档热度、SQLite 二阶加速度、🎯 抢回复雷达与蓝 V 5M 驾驶舱引擎
│   ├── radar.py                    # 六维反信息茧房全网破圈狩猎与中/英/日跨语种套利雷达引擎
│   ├── xrev_assets/                # 自包含 862 个 GraphQL 操作字典（开放 603 个只读 Query）与签名种子资源
│   ├── providers/                  # 6 大可插拔数据源适配器与 auto 智能降级路由器
│   ├── storage.py                  # SQLite WAL + FTS5 中英文混合全文检索与互动增长历史快照知识库
│   ├── digest.py                   # Markdown 研究简报生成器与可选 OpenAI 兼容 LLM 总结器
│   ├── service.py                  # 统一业务编排层
│   ├── mcp_server.py               # 标准 UTF-8 Stdio MCP Server（34 个工具 + 4 个资源）
│   ├── api_server.py               # Streamable HTTP MCP (/mcp) + Headless REST OpenAPI + 定时同步服务
│   ├── client_installer.py         # 17 款主流 AI 客户端自动识别、备份与无损配置注入器
│   ├── refresh_ops.py              # 在线 GraphQL queryId 与 txid 种子热更新模块
│   └── cli.py                      # 全功能命令行入口（全命令支持 --json）
├── integrations/antigravity-plugin/# 开箱即用的插件清单与 x-intel-research 技能包
└── tests/test_x_intel.py           # 自包含单元、协议握手与实网端到端测试套件
```

---

## 数据安全、合规边界与开源许可

- **本地数据完全隔离**：所有 SQLite 知识库文件、配置文件、导出的简报与你自己的登录凭证均仅保存在本机 `data/` 目录下（已在 `.gitignore` 中严格排除），不经过任何第三方服务器。
- **严格只读与合规设计**：底层引擎强制拒绝一切写操作（`mutation`），不提供任何发帖、刷量、自动点赞或关注功能；严格遵守平台安全边界，绝不绕过验证码（CAPTCHA）或反机器人挑战。
- **开源协议**：本项目基于 [MIT License](./LICENSE) 开源。

---

## 社区与交流

问题反馈、功能建议与使用交流：

- **X (Twitter)**：[@zhanx888](https://x.com/zhanx888)
- **Telegram**：[@zhanx888](https://t.me/zhanx888)
- **Telegram 频道**：[点击订阅频道](https://t.me/+qy1p4ZKVVv5kMTI1)
- **Telegram 交流群**：[点击加入交流群](https://t.me/+lHmFwetfHvkzMDE1)
