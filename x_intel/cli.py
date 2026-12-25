"""Command-line interface for X-Intel (AI & script-friendly with --json output)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from .models import SearchSpec
from .service import IntelService


def _print_output(data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    if "tweets" in data and isinstance(data["tweets"], list):
        header = []
        if data.get("provider_used"):
            header.append(f"数据源: {data['provider_used']}")
        header.append(f"命中: {data.get('count', len(data['tweets']))} 条")
        if "stored_new" in data:
            header.append(f"入库新增: {data['stored_new']} / 更新: {data.get('stored_updated', 0)}")
        print(" | ".join(header))
        for w in data.get("warnings") or []:
            print(f"[提示] {w}")
        print("-" * 72)
        for idx, tw in enumerate(data["tweets"], 1):
            m = tw.get("metrics") or {}
            print(
                f"{idx}. @{tw.get('author_username', '?')} ({tw.get('created_at', '')}) "
                f"[❤️{m.get('likes', 0)} 🔁{m.get('retweets', 0)} 💬{m.get('replies', 0)}]"
            )
            text = str(tw.get("text") or "").replace("\n", " ")
            print(f"   {text[:220]}")
            print(f"   {tw.get('url', '')}")
        return

    if "thread_tweets" in data:
        print(
            f"Thread 根贴: {data.get('root_tweet_id')} | 数据源: {data.get('provider_used')} | "
            f"作者连载: {data.get('thread_count')} 条 | 高赞评论: {data.get('replies_count')} 条"
        )
        for w in data.get("warnings") or []:
            print(f"[提示] {w}")
        print("=== 作者连载 ===")
        for idx, tw in enumerate(data["thread_tweets"], 1):
            print(f"[{idx}] @{tw.get('author_username')} ({tw.get('created_at')}): {tw.get('text')}")
        if data.get("replies"):
            print("=== 高赞评论 ===")
            for idx, rep in enumerate(data["replies"][:10], 1):
                m = rep.get("metrics") or {}
                print(f"[R{idx}] @{rep.get('author_username')} (❤️{m.get('likes', 0)}): {str(rep.get('text', ''))[:200]}")
        if data.get("export_path"):
            print(f"已导出 Markdown: {data['export_path']}")
        return

    print(json.dumps(data, ensure_ascii=False, indent=2))


def _split_csv(val: str) -> list[str]:
    return [x.strip() for x in (val or "").split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="自定义数据目录（默认 ./data）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出纯 JSON（供 AI / 自动化脚本解析）")

    p = argparse.ArgumentParser(prog="xintel", description="X-Intel: AI-native X.com intelligence collector")
    p.add_argument("--data-dir", default=None, help="自定义数据目录（默认 ./data）")
    p.add_argument("--json", action="store_true", help="输出纯 JSON（供 AI / 自动化脚本解析）")

    sub = p.add_subparsers(dest="command", required=True)

    # status
    sub.add_parser("status", parents=[common], help="查看所有数据源状态、代理与本地知识库统计")

    # search
    ps = sub.add_parser("search", parents=[common], help="按关键词与高级语法搜索 X.com 推文")
    ps.add_argument("query", nargs="?", default="", help="搜索关键词或高级语法")
    ps.add_argument("--from", dest="from_users", default="", help="限定博主（逗号分隔）")
    ps.add_argument("--hashtags", default="", help="限定标签（逗号分隔）")
    ps.add_argument("--min-likes", type=int, default=None)
    ps.add_argument("--min-retweets", type=int, default=None)
    ps.add_argument("--min-replies", type=int, default=None)
    ps.add_argument("--lang", default="")
    ps.add_argument("--since", default="", help="起始日期 YYYY-MM-DD")
    ps.add_argument("--until", default="", help="结束日期 YYYY-MM-DD")
    ps.add_argument("--include-retweets", action="store_true")
    ps.add_argument("--exclude-replies", action="store_true")
    ps.add_argument("--only-links", action="store_true")
    ps.add_argument("--only-media", action="store_true")
    ps.add_argument("--sort", choices=["top", "latest"], default="top")
    ps.add_argument("--limit", type=int, default=20)
    ps.add_argument("--provider", default="auto")
    ps.add_argument("--tags", default="", help="入库附加标签（逗号分隔）")
    ps.add_argument("--no-save", action="store_true")

    # user
    pu = sub.add_parser("user", parents=[common], help="拉取指定博主档案与最新动态（支持 @username 或纯数字 user_id）")
    pu.add_argument("username", help="博主用户名、主页链接或纯数字 user_id")
    pu.add_argument("--tab", choices=["tweets", "originals", "highlights", "articles", "photos", "videos"], default="tweets")
    pu.add_argument("--limit", type=int, default=20)
    pu.add_argument("--sort-by-likes", action="store_true", help="按最高点赞热度提取博主爆款代表作")
    pu.add_argument("--replies", action="store_true", help="包含回复")
    pu.add_argument("--provider", default="auto")
    pu.add_argument("--tags", default="")
    pu.add_argument("--no-save", action="store_true")

    # lookup-user
    plu = sub.add_parser("lookup-user", parents=[common], help="通过 @用户名 或纯数字 User ID 精确查询/反查博主档案")
    plu.add_argument("target", help="@username、主页 URL 或纯数字 user_id")
    plu.add_argument("--provider", default="auto")

    # search-users
    psu = sub.add_parser("search-users", parents=[common], help="按关键词/领域模糊搜索 X 博主账号")
    psu.add_argument("query", help="博主昵称或领域关键词")
    psu.add_argument("--limit", type=int, default=15)

    # trending
    ptr = sub.add_parser("trending", parents=[common], help="免登录获取 X 全球实时热榜爆款推文")
    ptr.add_argument("--limit", type=int, default=25)
    ptr.add_argument("--search-tab", action="store_true")
    ptr.add_argument("--tags", default="")
    ptr.add_argument("--no-save", action="store_true")

    # community
    pcm = sub.add_parser("community", parents=[common], help="免登录抓取公开 X 社群帖子")
    pcm.add_argument("community_id", help="社群 URL 或纯数字 ID")
    pcm.add_argument("--limit", type=int, default=20)
    pcm.add_argument("--tags", default="")
    pcm.add_argument("--no-save", action="store_true")

    # bookmarks
    pbk = sub.add_parser("bookmarks", parents=[common], help="同步或搜索个人 X 收藏夹（需 auth_token+ct0）")
    pbk.add_argument("--query", default="")
    pbk.add_argument("--limit", type=int, default=30)
    pbk.add_argument("--tags", default="")
    pbk.add_argument("--no-save", action="store_true")

    # tweet
    pt = sub.add_parser("tweet", parents=[common], help="抓取单条推文或 X Article 长文")
    pt.add_argument("target", help="推文 URL 或 Tweet ID")
    pt.add_argument("--provider", default="auto")
    pt.add_argument("--tags", default="")
    pt.add_argument("--no-save", action="store_true")

    # thread
    pth = sub.add_parser("thread", parents=[common], help="深挖完整 Thread 连载与评论区高赞回复")
    pth.add_argument("target", help="推文 URL 或 Tweet ID")
    pth.add_argument("--max-replies", type=int, default=30)
    pth.add_argument("--provider", default="auto")
    pth.add_argument("--export", action="store_true", help="同时导出 Markdown 归档")
    pth.add_argument("--tags", default="")
    pth.add_argument("--no-save", action="store_true")

    # list
    pl = sub.add_parser("list", parents=[common], help="拉取 X List 最新推文")
    pl.add_argument("target", help="List URL 或 List ID")
    pl.add_argument("--limit", type=int, default=30)
    pl.add_argument("--provider", default="auto")
    pl.add_argument("--tags", default="")
    pl.add_argument("--no-save", action="store_true")

    # watch
    pw = sub.add_parser("watch", parents=[common], help="管理博主 / List / 关键词监控清单")
    pw_sub = pw.add_subparsers(dest="watch_action", required=True)
    pw_sub.add_parser("ls", parents=[common], help="列出全部监控目标")
    pwa = pw_sub.add_parser("add", parents=[common], help="添加监控目标")
    pwa.add_argument("target_type", choices=["user", "list", "search"])
    pwa.add_argument("value")
    pwa.add_argument("--label", default="")
    pwa.add_argument("--provider", default="auto")
    pwa.add_argument("--interval", type=int, default=60)
    pwa.add_argument("--tags", default="")
    pwr = pw_sub.add_parser("rm", parents=[common], help="删除监控目标")
    pwr.add_argument("watch_id", type=int)

    # sync
    psy = sub.add_parser("sync", parents=[common], help="同步监控清单并增量入库")
    psy.add_argument("--id", dest="watch_id", type=int, default=None)
    psy.add_argument("--limit", type=int, default=20)

    # kb
    pkb = sub.add_parser("kb", parents=[common], help="在本地 SQLite FTS5 知识库中检索已收集的推文")
    pkb.add_argument("query", nargs="?", default="")
    pkb.add_argument("--author", default="")
    pkb.add_argument("--tag", default="")
    pkb.add_argument("--min-likes", type=int, default=None)
    pkb.add_argument("--since", default="")
    pkb.add_argument("--until", default="")
    pkb.add_argument("--sort", choices=["latest", "likes", "relevance"], default="latest")
    pkb.add_argument("--limit", type=int, default=30)

    # digest
    pdg = sub.add_parser("digest", parents=[common], help="导出结构化 Markdown 研报（可选 LLM 总结）")
    pdg.add_argument("--title", default="X.com 信息情报简报")
    pdg.add_argument("--query", default="")
    pdg.add_argument("--author", default="")
    pdg.add_argument("--tag", default="")
    pdg.add_argument("--min-likes", type=int, default=None)
    pdg.add_argument("--since", default="")
    pdg.add_argument("--until", default="")
    pdg.add_argument("--sort", choices=["likes", "latest", "relevance"], default="likes")
    pdg.add_argument("--limit", type=int, default=30)
    pdg.add_argument("--llm", action="store_true", help="调用已配置的 OpenAI 兼容接口生成中文摘要")

    # import-cookies
    pic = sub.add_parser("import-cookies", parents=[common], help="静默导入 X 会话 Cookie（零弹窗启用 Headless 无头模式）")
    pic.add_argument("--auth-token", default="")
    pic.add_argument("--ct0", default="")
    pic.add_argument("--file", dest="cookies_file", default=None)

    # browser-login
    pbl = sub.add_parser("browser-login", parents=[common], help="一次性交互登录 X.com 并保存持久化会话，后续全程 Headless 静默运行")
    pbl.add_argument("--wait", type=int, default=180)

    # serve (headless JSON HTTP API + scheduler)
    psv = sub.add_parser("serve", parents=[common], help="启动无界面后台 JSON HTTP API 服务（供多 Agent / Webhook / 定时任务调用）")
    psv.add_argument("--host", default=None)
    psv.add_argument("--port", type=int, default=None)

    # mcp
    sub.add_parser("mcp", parents=[common], help="启动标准 stdio MCP Server")

    # install-mcp
    from .client_installer import SUPPORTED_CLIENTS

    pim = sub.add_parser("install-mcp", parents=[common], help="检测、生成或一键无损写入 17 款主流 AI Agent 客户端的 MCP 配置")
    pim.add_argument(
        "--client",
        choices=SUPPORTED_CLIENTS,
        default="all",
        help="目标 Agent 软件客户端（传 detect 可扫描本机已安装的客户端）",
    )
    pim.add_argument("--write", action="store_true", help="直接合并写入该客户端的本地 MCP 配置文件")
    pim.add_argument("--port", type=int, default=18765, help="Streamable HTTP 模式端口")

    # refresh-ops
    prf = sub.add_parser("refresh-ops", parents=[common], help="在线同步最新 X.com 前端 GraphQL queryId 与 txid 种子")
    prf.add_argument("--rounds", type=int, default=3, help="递归扫描 JS chunk 轮数")

    return p


async def _run(args: argparse.Namespace) -> int:
    if args.command == "mcp":
        from .mcp_server import run_stdio_server

        await run_stdio_server(data_dir=args.data_dir)
        return 0

    if args.command == "install-mcp":
        from .client_installer import install_to_client

        res = install_to_client(args.client, write=args.write, http_port=args.port)
        _print_output(res, as_json=True)
        return 0

    if args.command == "refresh-ops":
        from .refresh_ops import refresh_bundled_assets

        res = await asyncio.to_thread(refresh_bundled_assets, args.rounds)
        _print_output(res, as_json=True)
        return 0

    if args.command == "serve":
        import uvicorn
        from .api_server import create_app

        svc = IntelService(data_dir=args.data_dir)
        host = args.host or svc.config.web_host
        port = args.port or svc.config.web_port
        app = create_app(data_dir=args.data_dir)
        config = uvicorn.Config(app, host=host, port=port, log_level="info")
        server = uvicorn.Server(config)
        await server.serve()
        return 0

    svc = IntelService(data_dir=args.data_dir)

    if args.command == "status":
        _print_output(svc.status(), as_json=True if args.json else False)
        return 0

    if args.command == "search":
        spec = SearchSpec(
            query=args.query,
            from_users=_split_csv(args.from_users),
            hashtags=_split_csv(args.hashtags),
            min_likes=args.min_likes,
            min_retweets=args.min_retweets,
            min_replies=args.min_replies,
            lang=args.lang,
            since=args.since,
            until=args.until,
            exclude_retweets=not args.include_retweets,
            exclude_replies=args.exclude_replies,
            only_links=args.only_links,
            only_media=args.only_media,
            sort=args.sort,
            limit=args.limit,
            provider=args.provider,
        )
        res = await svc.search(spec, save=not args.no_save, tags=_split_csv(args.tags))
        _print_output(res, args.json)
        return 0

    if args.command == "user":
        res = await svc.user_timeline(
            args.username,
            limit=args.limit,
            include_replies=args.replies,
            tab=args.tab,
            sort_by_likes=args.sort_by_likes,
            provider=args.provider,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "lookup-user":
        res = await svc.lookup_user(args.target, provider=args.provider)
        _print_output(res, args.json)
        return 0

    if args.command == "search-users":
        res = await svc.search_users(args.query, limit=args.limit)
        _print_output(res, args.json)
        return 0

    if args.command == "trending":
        res = await svc.trending(
            limit=args.limit,
            search_tab=args.search_tab,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "community":
        res = await svc.community_tweets(
            args.community_id,
            limit=args.limit,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "bookmarks":
        res = await svc.bookmarks(
            query=args.query,
            limit=args.limit,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "tweet":
        res = await svc.get_tweet(
            args.target,
            provider=args.provider,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "thread":
        res = await svc.get_thread(
            args.target,
            max_replies=args.max_replies,
            provider=args.provider,
            save=not args.no_save,
            export_markdown=args.export,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "list":
        res = await svc.list_tweets(
            args.target,
            limit=args.limit,
            provider=args.provider,
            save=not args.no_save,
            tags=_split_csv(args.tags),
        )
        _print_output(res, args.json)
        return 0

    if args.command == "watch":
        if args.watch_action == "ls":
            _print_output({"ok": True, "watches": svc.list_watches()}, args.json)
        elif args.watch_action == "add":
            res = svc.add_watch(
                target_type=args.target_type,
                value=args.value,
                label=args.label,
                provider_override=args.provider,
                interval_minutes=args.interval,
                tags=_split_csv(args.tags),
            )
            _print_output(res, args.json)
        elif args.watch_action == "rm":
            _print_output(svc.delete_watch(args.watch_id), args.json)
        return 0

    if args.command == "sync":
        res = await svc.sync_watchlist(watch_id=args.watch_id, limit_per_target=args.limit)
        _print_output(res, args.json)
        return 0

    if args.command == "kb":
        res = svc.kb_search(
            query=args.query,
            author=args.author,
            tag=args.tag,
            min_likes=args.min_likes,
            since=args.since,
            until=args.until,
            sort=args.sort,
            limit=args.limit,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "digest":
        res = await svc.export_digest(
            title=args.title,
            query=args.query,
            author=args.author,
            tag=args.tag,
            min_likes=args.min_likes,
            since=args.since,
            until=args.until,
            sort=args.sort,
            limit=args.limit,
            use_llm=args.llm,
            write_file=True,
        )
        if args.json:
            _print_output(res, True)
        else:
            print(f"已生成简报 ({res['count']} 条推文): {res['export_path']}")
        return 0

    if args.command == "import-cookies":
        res = svc.import_cookies(
            auth_token=args.auth_token,
            ct0=args.ct0,
            cookies_file=args.cookies_file,
        )
        _print_output(res, args.json)
        return 0

    if args.command == "browser-login":
        res = await svc.browser_login(wait_seconds=args.wait)
        _print_output(res, args.json)
        return 0

    return 1


def main() -> None:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
            sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args()
    try:
        code = asyncio.run(_run(args))
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"错误: {exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()
