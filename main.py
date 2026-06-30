#!/usr/bin/env python3
"""
AI Desktop Agent - 入口脚本

使用方式:
    # 设置环境变量
    export AI_AGENT_LLM_API_KEY="sk-xxx"
    export AI_AGENT_HEADLESS="false"

    # 运行一阶段任务（知乎）
    python main.py --stage zhihu --task "写一篇关于AI的文章并发布"

    # 使用已有操作手册快速执行
    python main.py --stage zhihu --task "写一篇文章" --use-playbook

    # 只生成配图
    python main.py --generate-image "A futuristic AI robot" --output cover.png

支持的任务（一阶段 - 知乎）:
    - 登录: "登录知乎"
    - 写文章: "写一篇关于{topic}的文章"
    - 完整流程: "登录知乎，写一篇关于AI的文章并配图发布，然后搜索这篇文章并评论点赞收藏"
"""
import asyncio
import argparse
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config.settings import load_config, Config


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AI Desktop Agent - AI桌面操控Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  %(prog)s --stage zhihu --task "写一篇关于Python的文章"
  %(prog)s --stage zhihu --task "登录知乎并写文章发布" --headless
  %(prog)s --generate-image "A futuristic city" --output city.png
  %(prog)s --list-playbooks
        """
    )

    parser.add_argument("--stage", choices=["zhihu", "wps", "wechat"],
                       default="zhihu", help="选择阶段 (默认: zhihu)")
    parser.add_argument("--task", type=str, help="任务描述")
    parser.add_argument("--headless", action="store_true",
                       help="无头模式（不显示浏览器窗口）")
    parser.add_argument("--use-playbook", action="store_true",
                       help="优先使用已有操作手册")

    parser.add_argument("--article-title", type=str, help="文章标题")
    parser.add_argument("--article-content", type=str, help="文章正文")
    parser.add_argument("--article-topic", type=str, help="文章主题（用于自动生成）")
    parser.add_argument("--no-image", action="store_true", help="不生成配图")

    parser.add_argument("--generate-image", type=str, help="生成配图（输入描述）")
    parser.add_argument("--output", type=str, default="output.png", help="输出文件路径")

    parser.add_argument("--list-playbooks", action="store_true",
                       help="列出所有操作手册")
    parser.add_argument("--playbook-dir", type=str, help="操作手册目录")

    parser.add_argument("--api-key", type=str, help="LLM API密钥")
    parser.add_argument("--model", type=str, help="LLM模型名称")

    parser.add_argument("--slow-mo", type=int, help="操作延迟(ms)")
    parser.add_argument("--verbose", "-v", action="store_true", help="详细输出")

    return parser.parse_args()


def setup_directories(config: Config):
    dirs = [
        config.output_dir,
        config.screenshot_dir,
        config.error_screenshot_dir,
        config.playbook_dir,
        os.path.join(config.playbook_dir, "zhihu"),
        os.path.join(config.playbook_dir, "wps"),
        os.path.join(config.playbook_dir, "wechat"),
    ]
    for d in dirs:
        Path(d).mkdir(parents=True, exist_ok=True)


async def run_zhihu_task(config: Config, args: argparse.Namespace):
    from core.agent import Agent
    from core.llm import LLMClient
    from core.playbook import PlaybookManager
    from core.metrics import MetricsTracker
    from utils.browser import BrowserManager
    from utils.image import ImageGenerator
    from stages.zhihu import ZhihuStage

    print("=" * 50)
    print("  AI Desktop Agent - 知乎Stage")
    print("=" * 50)
    print(f"Task: {args.task}")
    print(f"Headless: {config.headless}")
    print("-" * 50)

    # 初始化组件
    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)
    playbook_mgr = PlaybookManager(config.playbook_dir)
    browser = BrowserManager(
        headless=config.headless,
        slow_mo=config.slow_mo,
        viewport=config.viewport,
        user_data_dir=os.path.join(config.playbook_dir, "zhihu", "browser_data")
    )
    image_gen = ImageGenerator(config.image_api_key, config.image_api_base)

    # 启动浏览器
    print("[1/6] 启动浏览器...")
    page = await browser.start()

    # 创建知乎Stage
    zhihu = ZhihuStage(browser, image_gen, llm)

    try:
        # 登录
        print("[2/6] 登录知乎（请扫码或使用session）...")
        logged_in = await zhihu.login(session_file=config.zhihu_session_file)
        if not logged_in:
            print("登录失败，退出")
            return
        print("  登录成功")

        # 执行任务
        if "写文章" in args.task or "发布" in args.task:
            print("[3/6] 写文章...")
            title = args.article_title or "AI发展现状与展望"
            content = args.article_content or ""

            if args.article_topic and not content:
                print(f"  使用LLM生成文章主题: {args.article_topic}")

            article = await zhihu.write_article(
                title=title,
                content=content,
                generate_image=not args.no_image
            )
            print(f"  文章撰写完成: {article.title}")

            if article.image_path:
                print(f"  配图已生成: {article.image_path}")

            if "发布" in args.task:
                print("[4/6] 发布文章...")
                url = await zhihu.publish_article(article)
                print(f"  发布成功: {url}")
            else:
                url = ""

        # 搜索和互动
        if "搜索" in args.task or "评论" in args.task or "点赞" in args.task:
            print("[5/6] 搜索文章...")
            search_keyword = args.article_title or title
            article_url = await zhihu.search_article(search_keyword)
            print(f"  找到文章: {article_url}")

            if "评论" in args.task:
                print("  发表评论...")
                comment = "这篇文章写得很好，收获很大！"
                await zhihu.comment_article(article_url, comment)
                print("  评论成功")

            actions = []
            if "点赞" in args.task or "喜欢" in args.task:
                await zhihu.like_article(article_url)
                actions.append("点赞")
            if "收藏" in args.task:
                await zhihu.collect_article(article_url)
                actions.append("收藏")
            if "喜欢" in args.task:
                await zhihu.thank_article(article_url)
                actions.append("喜欢")

            if actions:
                print(f"[6/6] 互动完成: {', '.join(actions)}")

        print("-" * 50)
        print("All tasks completed successfully!")

    except Exception as e:
        print(f"Error: {e}")
        await browser.take_screenshot(os.path.join(config.error_screenshot_dir, "error.png"))
        raise

    finally:
        print("Closing browser...")
        await asyncio.sleep(3)
        await browser.stop()


async def run_generate_image(config: Config, args: argparse.Namespace):
    from utils.image import ImageGenerator

    print(f"Generating image: {args.generate_image}")
    gen = ImageGenerator(config.image_api_key, config.image_api_base)
    path = await gen.generate_by_api(args.generate_image, args.output)
    print(f"Image saved: {path}")


async def list_playbooks(config: Config):
    playbook_dir = Path(config.playbook_dir)
    if not playbook_dir.exists():
        print("No playbooks found")
        return

    print("Playbooks:")
    for stage_dir in playbook_dir.iterdir():
        if stage_dir.is_dir() and not stage_dir.name.startswith("."):
            files = list(stage_dir.glob("*.json"))
            print(f"  [{stage_dir.name}] {len(files)} playbooks")
            for f in files:
                print(f"    - {f.stem}")


async def main():
    args = parse_args()

    config = load_config(
        llm_api_key=args.api_key or os.getenv("AI_AGENT_LLM_API_KEY", ""),
        llm_model=args.model or os.getenv("AI_AGENT_LLM_MODEL", "deepseek-chat"),
        headless=args.headless,
        playbook_dir=args.playbook_dir,
        slow_mo=args.slow_mo,
    )

    setup_directories(config)

    if args.list_playbooks:
        await list_playbooks(config)
        return

    if args.generate_image:
        await run_generate_image(config, args)
        return

    if args.task:
        if args.stage == "zhihu":
            await run_zhihu_task(config, args)
        elif args.stage == "wps":
            print("WPS Stage is under development...")
        elif args.stage == "wechat":
            print("WeChat Stage is under development...")
        return

    print("AI Desktop Agent")
    print("Use --task to specify a task, or --help for usage information")
    print("")
    print("Examples:")
    print('  python main.py --stage zhihu --task "写一篇关于AI的文章并发布"')
    print('  python main.py --stage zhihu --task "登录知乎"')
    print('  python main.py --stage zhihu --task "搜索文章并评论点赞"')


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nUser interrupted")
        sys.exit(0)
    except Exception as e:
        print(f"\nError: {e}")
        sys.exit(1)
