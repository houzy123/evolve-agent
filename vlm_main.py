#!/usr/bin/env python3
"""
AI Desktop Agent - VLM 视觉驱动模式

真正的 AI Agent：看屏幕截图 → LLM 理解 → 自己决定操作 → 执行 → 验证

不再依赖预定义坐标或固定步骤，Agent 自己观察、思考、行动。

Usage::

    # 知乎任务（VLM 模式）
    python vlm_main.py --app zhihu --task "登录知乎并写一篇文章"

    # WPS 任务（VLM 模式）
    python vlm_main.py --app wps --task "打开WPS写一篇文章导出PDF"

    # 微信任务（VLM 模式）
    python vlm_main.py --app wechat --task "搜索火眼审阅关注并发消息"
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config.settings import load_config
from core.llm import LLMClient
from core.vlm_agent import VLMAgent
from core.executor import BrowserExecutor, DesktopExecutor
from core.metrics import MetricsTracker


def parse_args():
    parser = argparse.ArgumentParser(
        description="AI Desktop Agent - VLM 视觉驱动模式",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 知乎（浏览器）
  %(prog)s --app zhihu --task "登录知乎并写文章发布"

  # WPS（桌面客户端）
  %(prog)s --app wps --task "写一篇文章并导出PDF"

  # 微信（桌面客户端）
  %(prog)s --app wechat --task "搜索火眼审阅关注并发消息"

  # 通用（Agent 自己判断用什么）
  %(prog)s --task "打开微信搜索火眼审阅关注并发消息"
        """,
    )
    parser.add_argument("--app", choices=["zhihu", "wps", "wechat", "auto"],
                       default="auto", help="目标应用（auto 让 Agent 自己判断）")
    parser.add_argument("--task", required=True, help="任务描述（自然语言）")
    parser.add_argument("--headless", action="store_true", help="无头模式")
    parser.add_argument("--max-steps", type=int, default=30, help="最大步数")
    parser.add_argument("--api-key", type=str, help="LLM API Key")
    parser.add_argument("--model", type=str, help="LLM 模型")
    parser.add_argument("-v", "--verbose", action="store_true", help="详细输出")
    return parser.parse_args()


async def main():
    args = parse_args()

    # 加载配置
    config = load_config(
        llm_api_key=args.api_key,
        llm_model=args.model or "deepseek-chat",
        headless=args.headless,
    )

    # 创建输出目录
    Path("./output/screenshots").mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("  AI Desktop Agent - VLM 视觉驱动模式")
    print("=" * 60)
    print(f"  模型: {config.llm_model}")
    print(f"  应用: {args.app}")
    print(f"  任务: {args.task}")
    print(f"  最大步数: {args.max_steps}")
    print("=" * 60)

    # 初始化 LLM
    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)

    # 根据应用选择执行器
    if args.app in ("zhihu",):
        executor = BrowserExecutor(
            headless=config.headless,
            slow_mo=500,  # VLM 模式下慢一点，方便观察
        )
    else:
        executor = DesktopExecutor()

    # 启动执行器
    await executor.setup()

    # 如果是浏览器应用，先导航到对应页面
    if args.app == "zhihu":
        if hasattr(executor, 'page') and executor.page:
            await executor.page.goto("https://www.zhihu.com")
            await asyncio.sleep(2)

    # 创建 VLM Agent
    metrics = MetricsTracker()
    agent = VLMAgent(
        llm_client=llm,
        executor=executor,
        metrics_tracker=metrics,
        max_steps=args.max_steps,
    )

    try:
        # 运行任务
        success = await agent.run(args.task)

        # 输出结果
        print("\n" + "=" * 60)
        print("  任务结果:")
        print(f"    状态: {'成功' if success else '失败'}")
        print(f"    步数: {agent.step_count}")

        # 输出操作历史
        if agent.action_history:
            print(f"\n  操作历史:")
            for h in agent.action_history:
                status = "✓" if h['success'] else "✗"
                print(f"    {status} Step {h['step']}: {h['action']} - {h['target']}")

        # 输出 Metrics
        m = metrics.current_metrics
        if m:
            print(f"\n  Metrics:")
            print(f"    耗时: {m.duration_total:.1f}s")
            print(f"    成功步数: {m.steps_success}/{m.steps_total}")

        print("=" * 60)

    except KeyboardInterrupt:
        print("\n用户中断")
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await executor.teardown()


if __name__ == "__main__":
    asyncio.run(main())
