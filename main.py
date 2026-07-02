#!/usr/bin/env python3
"""
AI Desktop Agent - 统一框架入口

一个框架完成三个阶段（知乎网页/WPS客户端/微信客户端），
所有Stage通过统一的 ActionExecutor 执行操作。

Usage::

    # 一阶段：知乎
    python main.py --stage zhihu --task "登录知乎"
    python main.py --stage zhihu --task "写一篇关于AI的文章并发布"

    # 二阶段：WPS
    python main.py --stage wps --task "写一篇文章并导出PDF"

    # 三阶段：微信
    python main.py --stage wechat --task "搜索火眼审阅并关注发消息"
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config.settings import load_config
from core.llm import LLMResponse


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AI Desktop Agent - 统一框架驱动桌面操控",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 一阶段：知乎
  %(prog)s --stage zhihu --task "登录知乎"
  %(prog)s --stage zhihu --task "写AI文章配图发布，搜索并评论点赞收藏"

  # 二阶段：WPS
  %(prog)s --stage wps --task "写一篇文章导出PDF" --title "AI发展" --content "..."

  # 三阶段：微信
  %(prog)s --stage wechat --task "搜索火眼审阅关注发消息"

  # 其他
  %(prog)s --list-playbooks
  %(prog)s --stage zhihu --task "登录知乎" --headless
        """,
    )

    parser.add_argument(
        "--stage",
        choices=["zhihu", "wps", "wechat"],
        default="zhihu",
        help="选择阶段 (默认: zhihu)",
    )
    parser.add_argument("--task", type=str, help="任务描述")
    parser.add_argument("--headless", action="store_true", help="无头模式")
    parser.add_argument("--use-playbook", action="store_true", help="优先使用操作手册")

    # 文章参数
    parser.add_argument("--title", type=str, help="文章标题")
    parser.add_argument("--content", type=str, help="文章正文")
    parser.add_argument("--topic", type=str, help="文章主题（LLM自动生成）")
    parser.add_argument("--no-image", action="store_true", help="不生成配图")

    # 微信参数
    parser.add_argument("--account", type=str, default="火眼审阅", help="公众号名称")
    parser.add_argument("--message", type=str, default="你好，关注你们的公众号了！", help="私信内容")

    # 操作手册
    parser.add_argument("--list-playbooks", action="store_true", help="列出操作手册")
    parser.add_argument("--playbook-dir", type=str, help="操作手册目录")

    # LLM配置
    parser.add_argument("--api-key", type=str, help="LLM API密钥")
    parser.add_argument("--base-url", type=str, help="LLM Base URL")
    parser.add_argument("--model", type=str, help="LLM模型")

    parser.add_argument("--slow-mo", type=int, help="操作延迟(ms)")
    parser.add_argument("-v", "--verbose", action="store_true", help="详细输出")

    return parser.parse_args()


def setup_dirs(config):
    """创建必要目录"""
    for d in [
        config.output_dir,
        config.screenshot_dir,
        config.error_screenshot_dir,
        config.playbook_dir,
        os.path.join(config.playbook_dir, "zhihu"),
        os.path.join(config.playbook_dir, "wps"),
        os.path.join(config.playbook_dir, "wechat"),
    ]:
        Path(d).mkdir(parents=True, exist_ok=True)


async def run_zhihu(config, args):
    """运行知乎Stage（一阶段）- 使用BrowserExecutor"""
    from core.executor import BrowserExecutor
    from core.llm import LLMClient
    from core.metrics import MetricsTracker
    from core.playbook import PlaybookManager
    from stages.zhihu import ZhihuStage
    from utils.image import ImageGenerator

    print("=" * 55)
    print("  Stage 1/3: 知乎 (网页) - BrowserExecutor")
    print("=" * 55)
    print(f"  Task : {args.task}")
    print(f"  Model: {config.llm_model}")
    print("-" * 55)

    # 初始化统一框架组件
    metrics = MetricsTracker()
    metrics.start_task(args.task, "zhihu")

    playbook = PlaybookManager(config.playbook_dir)
    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)
    image_gen = ImageGenerator(
        api_key=config.image_api_key,
        api_base=config.image_api_base,
        llm_client=llm,  # 传入LLM客户端用于生成精美HTML封面
    )

    # 创建执行器（BrowserExecutor用于网页）
    # 如果存在 session 文件，自动传入以恢复登录状态
    executor = BrowserExecutor(
        headless=config.headless,
        slow_mo=config.slow_mo or 100,
        storage_state=config.zhihu_session_file,
        metrics_tracker=metrics,
    )

    # 启动执行器
    await executor.setup()

    # 创建Stage（注入执行器）
    stage = ZhihuStage(
        executor=executor,
        llm_client=llm,
        image_generator=image_gen,
        playbook_manager=playbook,
        metrics_tracker=metrics,
    )

    try:
        # ── 登录 ──
        if "登录" in args.task:
            print("\n[1/4] 登录知乎...")
            success = await stage.login(session_file=config.zhihu_session_file)
            if not success:
                print("[-] 登录失败")
                return
            print("[+] 登录成功")

        # ── 写文章 ──
        if "写文章" in args.task or "发布" in args.task:
            print("\n[2/4] 写文章...")
            title = args.title or "AI发展现状与展望"
            content = args.content or ""

            # 如果提供了 topic 但没有 content，用 LLM 生成文章
            if args.topic and not content:
                print(f"  [*] LLM 生成文章: topic='{args.topic}'")
                generated_title, generated_content = await stage._generate_article_content(args.topic)
                # 如果用户没有指定标题，使用 LLM 生成的标题
                if not args.title:
                    title = generated_title
                content = generated_content
                print(f"  [+] 生成完成: '{title}' ({len(content)} 字符)")

            article = await stage.write_article(
                title=title,
                content=content,
                generate_image=not args.no_image,
            )
            print(f"[+] 文章完成: {article.title}")

        # ── 发布 ──
        if "发布" in args.task:
            print("\n[3/4] 发布文章...")
            url = await stage.publish_article()
            print(f"[+] 发布成功: {url}")

        # ── 搜索+互动 ──
        if "搜索" in args.task or "评论" in args.task or "点赞" in args.task:
            print("\n[4/4] 搜索并互动...")
            keyword = args.title or "AI发展"
            article_url = await stage.search_article(keyword)

            if "评论" in args.task:
                await stage.comment_article(article_url, "写得很好，学到了！")
                print("[+] 评论成功")
            if "点赞" in args.task:
                await stage.like_article(article_url)
                print("[+] 点赞成功")
            if "收藏" in args.task:
                await stage.collect_article(article_url)
                print("[+] 收藏成功")

        # 输出指标
        m = metrics.finish_task(success=True)
        if m:
            print("\n" + "=" * 55)
            print("  Metrics:")
            print(f"    Duration : {m.duration_total:.1f}s")
            print(f"    Steps    : {m.steps_success}/{m.steps_total}")
            print(f"    Tokens   : {m.llm_tokens_input + m.llm_tokens_output}")
            print(f"    Cost     : ¥{m.llm_cost_cny:.4f}")
            print("=" * 55)

    except Exception as e:
        print(f"\n[-] Error: {e}")
    finally:
        await executor.teardown()


async def run_wps(config, args):
    """运行WPS Stage（二阶段）- 使用DesktopExecutor"""
    from core.executor import DesktopExecutor
    from core.metrics import MetricsTracker
    from core.playbook import PlaybookManager
    from stages.wps import WPSStage

    print("=" * 55)
    print("  Stage 2/3: WPS (客户端) - DesktopExecutor")
    print("=" * 55)
    print(f"  Task: {args.task}")
    print("-" * 55)

    metrics = MetricsTracker()
    metrics.start_task(args.task, "wps")
    playbook = PlaybookManager(config.playbook_dir)

    # 创建执行器（DesktopExecutor用于桌面客户端）
    executor = DesktopExecutor(metrics_tracker=metrics)
    await executor.setup()

    stage = WPSStage(
        executor=executor,
        playbook_manager=playbook,
        metrics_tracker=metrics,
    )

    try:
        title = args.title or "AI发展现状与展望"
        content = args.content or (
            "人工智能（AI）是计算机科学的一个分支，"
            "致力于创造能够模拟人类智能的系统。"
        )

        if "写" in args.task:
            doc = await stage.write_document(title, content)
            print(f"[+] 文章完成: {doc.title}")

        if "格式" in args.task or "样式" in args.task:
            await stage.set_formatting()
            print("[+] 格式设置完成")

        if "保存" in args.task:
            path = await stage.save_document(title=title)
            print(f"[+] 已保存: {path}")

        if "PDF" in args.task or "pdf" in args.task or "导出" in args.task:
            pdf_path = await stage.export_pdf(title=title)
            print(f"[+] PDF导出: {pdf_path}")

        if "full" in args.task.lower() or "完整" in args.task:
            result = await stage.full_task(title=title, content=content)
            print(f"[+] 完整任务完成: {result}")

        metrics.finish_task(success=True)

    except Exception as e:
        print(f"\n[-] Error: {e}")
    finally:
        await executor.teardown()


async def run_wechat(config, args):
    """运行微信Stage（三阶段）- 使用DesktopExecutor"""
    from core.executor import DesktopExecutor
    from core.metrics import MetricsTracker
    from core.playbook import PlaybookManager
    from stages.wechat import WeChatStage

    print("=" * 55)
    print("  Stage 3/3: 微信 (客户端) - DesktopExecutor")
    print("=" * 55)
    print(f"  Task   : {args.task}")
    print(f"  Account: {args.account}")
    print("-" * 55)

    metrics = MetricsTracker()
    metrics.start_task(args.task, "wechat")
    playbook = PlaybookManager(config.playbook_dir)

    # DesktopExecutor用于桌面客户端
    executor = DesktopExecutor(metrics_tracker=metrics)
    await executor.setup()

    stage = WeChatStage(
        executor=executor,
        playbook_manager=playbook,
        metrics_tracker=metrics,
    )

    try:
        account = args.account or "火眼审阅"
        message = args.message or "你好，关注你们的公众号了！"

        if "搜索" in args.task or "关注" in args.task or "发" in args.task:
            await stage.search_official_account(account, "服务号")
            print(f"[+] 搜索完成: {account}")

        if "关注" in args.task:
            await stage.click_service_account(account)
            await stage.follow_account()
            print("[+] 关注成功")

        if "发" in args.task or "消息" in args.task or "私信" in args.task:
            await stage.send_message(message)
            print("[+] 消息已发送")

        if "full" in args.task.lower() or "完整" in args.task:
            result = await stage.full_task(account, message)
            print(f"[+] 完整任务完成: {result}")

        metrics.finish_task(success=True)

    except Exception as e:
        print(f"\n[-] Error: {e}")
    finally:
        await executor.teardown()


async def list_playbooks(config):
    """列出所有操作手册"""
    from core.playbook import PlaybookManager

    pb = PlaybookManager(config.playbook_dir)
    print("\n操作手册 (Playbooks):")
    print("-" * 40)
    for stage in ["zhihu", "wps", "wechat"]:
        playbooks = pb.list_by_stage(stage)
        print(f"\n  [{stage.upper()}] {len(playbooks)} 个:")
        for p in playbooks:
            print(f"    - {p.task} (成功率: {p.success_rate:.0%}, 执行{p.execution_count}次)")
    print()


async def main():
    args = parse_args()

    # 加载配置
    config = load_config(
        llm_api_key=args.api_key,
        llm_base_url=args.base_url,
        llm_model=args.model,
        headless=args.headless,
        playbook_dir=args.playbook_dir,
        slow_mo=args.slow_mo,
    )
    setup_dirs(config)

    # 路由
    if args.list_playbooks:
        await list_playbooks(config)
        return

    if not args.task:
        print("AI Desktop Agent - 统一框架")
        print("请使用 --task 指定任务，或 --help 查看帮助\n")
        print("阶段:")
        print("  一阶段(zhihu): 登录/写文章/配图/发布/搜索/评论/点赞/收藏")
        print("  二阶段(wps)  : 打开/新建/写/格式/保存/导出PDF")
        print("  三阶段(wechat): 打开/搜索公众号/关注/发私信")
        return

    if args.stage == "zhihu":
        await run_zhihu(config, args)
    elif args.stage == "wps":
        await run_wps(config, args)
    elif args.stage == "wechat":
        await run_wechat(config, args)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n用户中断")
        sys.exit(0)
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
