#!/usr/bin/env python3
"""
AI Desktop Agent — EVOLVE架构入口

核心创新：
- 智能调度器：自动选择Turbo/Checkpoint/Planning三种模式
- 进化式Playbook：自动记录、更新、优化
- 零感知Turbo模式：复用操作时零LLM调用、零Token消耗

Usage::

    # 知乎一阶段（自动选择最优模式）
    python main.py --stage zhihu --task "登录知乎"
    python main.py --stage zhihu --task "写AI文章配图发布" --title "AI发展" --topic "人工智能"

    # 查看Playbook统计
    python main.py --list-playbooks
"""

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config.settings import load_config
from core.dispatcher import ExecutionResult, ExecutionMode, SmartDispatcher
from core.executor import BrowserExecutor, DesktopExecutor
from core.llm import LLMClient
from core.metrics import MetricsTracker
from core.playbook import PlaybookManager
from utils.image import ImageGenerator


def parse_args():
    parser = argparse.ArgumentParser(
        description="AI Desktop Agent — EVOLVE架构（操作手册驱动）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
核心创新:
  Turbo模式: 零LLM调用 / 零Token / 30秒完成
  Checkpoint模式: 关键检查点验证 / 少量Token
  Planning模式: 完整LLM规划 / 一次性消耗 / 自动记录Playbook

示例:
  # 一阶段：知乎
  python main.py --stage zhihu --task "登录知乎"
  python main.py --stage zhihu --task "写AI文章配图发布" --title "AI" --topic "人工智能"
  python main.py --stage zhihu --task "搜索并评论点赞收藏" --title "AI"

  # 查看Playbook
  python main.py --list-playbooks

  # 强制模式
  python main.py --stage zhihu --task "登录知乎" --mode turbo
        """,
    )

    parser.add_argument("--stage", choices=["zhihu", "wps", "wechat"], default="zhihu")
    parser.add_argument("--task", type=str, help="任务描述")
    parser.add_argument("--mode", choices=["turbo", "checkpoint", "planning", "auto"], default="auto",
                       help="强制执行模式（auto=自动选择）")

    # 文章参数
    parser.add_argument("--title", type=str, help="文章标题")
    parser.add_argument("--content", type=str, help="文章正文")
    parser.add_argument("--topic", type=str, help="文章主题（LLM生成）")
    parser.add_argument("--no-image", action="store_true", help="不生成配图")

    # 微信参数
    parser.add_argument("--account", type=str, default="火眼审阅")
    parser.add_argument("--message", type=str, default="你好！")

    # 配置
    parser.add_argument("--list-playbooks", action="store_true")
    parser.add_argument("--api-key", type=str)
    parser.add_argument("--base-url", type=str)
    parser.add_argument("--model", type=str)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--slow-mo", type=int)

    return parser.parse_args()


def setup_dirs(config):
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


def print_result(result: ExecutionResult):
    """打印执行结果。"""
    mode_emoji = {
        ExecutionMode.TURBO_REPLAY: "⚡",
        ExecutionMode.CHECKPOINT_VALIDATE: "🔍",
        ExecutionMode.FULL_PLANNING: "🧠",
    }

    print("\n" + "=" * 55)
    print(f"  {mode_emoji.get(result.mode, '')} 执行结果")
    print("=" * 55)
    print(f"  模式: {result.mode.value}")
    print(f"  状态: {'✓ 成功' if result.success else '✗ 失败'}")
    print(f"  步数: {result.steps_executed}")
    print(f"  LLM调用: {result.llm_calls}")
    print(f"  耗时: {result.duration:.1f}秒")
    print(f"  消息: {result.message}")
    print("=" * 55)


async def run_zhihu(config, args):
    """运行知乎阶段 — EVOLVE架构。"""
    print("=" * 55)
    print("  知乎阶段 — EVOLVE架构")
    print("=" * 55)

    # 初始化组件
    metrics = MetricsTracker()
    metrics.start_task(args.task, "zhihu")

    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)
    playbook_mgr = PlaybookManager(config.playbook_dir)
    image_gen = ImageGenerator(config.image_api_key, config.image_api_base, llm_client=llm)

    # 创建执行器
    executor = BrowserExecutor(
        headless=config.headless,
        slow_mo=config.slow_mo or 100,
        storage_state=config.zhihu_session_file,
        metrics_tracker=metrics,
    )
    await executor.setup()

    # 创建智能调度器
    dispatcher = SmartDispatcher(
        executor=executor,
        llm_client=llm,
        playbook_manager=playbook_mgr,
        metrics_tracker=metrics,
    )

    # 准备变量
    variables = {}
    if args.title:
        variables["title"] = args.title
    if args.content:
        variables["content"] = args.content
    if args.topic:
        variables["topic"] = args.topic

    try:
        # 处理复合任务
        if "写文章" in args.task or "发布" in args.task:
            # 写文章子任务
            if args.topic and not args.content:
                # LLM生成内容
                from stages.zhihu import ZhihuStage
                zhihu = ZhihuStage(executor, llm, image_gen, playbook_mgr, metrics)
                title, content = await zhihu._generate_article_content(args.topic)
                if not args.title:
                    variables["title"] = title
                variables["content"] = content

            # 写文章+配图
            write_task = f"知乎写文章-{variables.get('title', '文章')[:20]}"
            result = await dispatcher.execute(write_task, "zhihu", variables)
            print_result(result)

            # 发布
            if "发布" in args.task:
                publish_result = await dispatcher.execute("知乎发布文章", "zhihu", variables)
                print_result(publish_result)

        elif "搜索" in args.task or "评论" in args.task or "点赞" in args.task:
            # 搜索+互动任务
            if args.title:
                variables["keyword"] = args.title

            if "搜索" in args.task:
                result = await dispatcher.execute("知乎搜索文章", "zhihu", variables)
                print_result(result)

            # 评论、点赞、收藏
            for action in ["评论", "点赞", "收藏"]:
                if action in args.task:
                    task_name = f"知乎{action}文章"
                    result = await dispatcher.execute(task_name, "zhihu", variables)
                    print_result(result)

        elif "登录" in args.task:
            result = await dispatcher.execute("知乎登录", "zhihu", variables)
            print_result(result)

        else:
            # 通用任务
            result = await dispatcher.execute(args.task, "zhihu", variables)
            print_result(result)

        # 输出总指标
        m = metrics.finish_task(success=True)
        if m:
            print(f"\n  📊 总Metrics:")
            print(f"     耗时: {m.duration_total:.1f}s")
            print(f"     步骤: {m.steps_success}/{m.steps_total}")
            print(f"     Token: {m.llm_tokens_input + m.llm_tokens_output}")
            print(f"     费用: ¥{m.llm_cost_cny:.4f}")

    except Exception as e:
        print(f"\n[-] 错误: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await executor.teardown()


async def list_playbooks(config):
    """列出所有Playbook。"""
    pb = PlaybookManager(config.playbook_dir)
    print("\n📚 Playbook列表:")
    print("-" * 50)

    for stage in ["zhihu", "wps", "wechat"]:
        playbooks = pb.list_by_stage(stage)
        if playbooks:
            print(f"\n  [{stage.upper()}] {len(playbooks)} 个:")
            for p in playbooks:
                mode = "⚡" if p.success_rate > 0.85 else "🔍" if p.success_rate > 0.5 else "🧠"
                print(f"    {mode} {p.task}")
                print(f"       成功率: {p.success_rate:.0%} | 执行{p.execution_count}次 | 平均{p.avg_duration:.0f}s")

    # 统计
    total = sum(len(pb.list_by_stage(s)) for s in ["zhihu", "wps", "wechat"])
    print(f"\n  总计: {total} 个Playbook")
    print("-" * 50)


async def main():
    args = parse_args()

    config = load_config(
        llm_api_key=args.api_key,
        llm_base_url=args.base_url,
        llm_model=args.model,
        headless=args.headless,
        slow_mo=args.slow_mo,
    )
    setup_dirs(config)

    if args.list_playbooks:
        await list_playbooks(config)
        return

    if not args.task:
        print("AI Desktop Agent — EVOLVE架构")
        print("使用 --task 指定任务，或 --help 查看帮助")
        return

    if args.stage == "zhihu":
        await run_zhihu(config, args)
    elif args.stage == "wps":
        print("🚧 WPS阶段开发中...")
    elif args.stage == "wechat":
        print("🚧 微信阶段开发中...")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n用户中断")
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
