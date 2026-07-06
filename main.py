#!/usr/bin/env python3
"""
AI Desktop Agent — EVOLVE 2.0 认知-记忆混合架构入口

核心创新：
- 认知-记忆混合架构：通用Agent负责"思考"，操作手册负责"执行"
- 认知层（Cognitive）：Agent（UI-TARS）看屏幕规划/修复，只在需要时思考
- 记忆层（Memory）：Playbook直接回放，日常执行零Token
- 进化层（Evolution）：Agent教一次，Playbook记永远

课题：通过"操作手册"优化"通用Agent"操控电脑桌面的效率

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

# EVOLVE 2.0: 认知-记忆混合架构（可选）
try:
    from core.orchestrator import Orchestrator
    ORCHESTRATOR_AVAILABLE = True
except ImportError:
    ORCHESTRATOR_AVAILABLE = False

# Agent集成（可选依赖）
try:
    from core.agents.agent_manager import AgentManager
    AGENT_AVAILABLE = True
except ImportError:
    AGENT_AVAILABLE = False


def parse_args():
    parser = argparse.ArgumentParser(
        description="AI Desktop Agent — EVOLVE架构（操作手册驱动）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
核心创新:
  认知-记忆混合: Agent(UI-TARS)思考 + Playbook执行 + Evolution学习
  Turbo模式: Playbook直接回放 / 零LLM调用 / 零Token / 6秒完成
  Agent规划: 首次/异常时Agent看屏幕规划 / 只发生一次
  进化学习: Agent教一次 → Playbook记永远 → 下次零Token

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
    # EVOLVE 2.0: 认知-记忆混合架构开关
    parser.add_argument("--cognitive", action="store_true",
                       help="启用认知-记忆混合架构（Agent规划+Playbook执行+Evolution学习）")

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


def _create_dispatcher(executor, llm, playbook_mgr, metrics, agent_manager, use_cognitive=False):
    """创建任务调度器：SmartDispatcher 或 Orchestrator（认知-记忆混合架构）

    Args:
        use_cognitive: 是否启用认知-记忆混合架构（EVOLVE 2.0）
            True  → Orchestrator: Agent(UI-TARS)规划 + Playbook执行 + Evolution学习
            False → SmartDispatcher: 经典Turbo/Checkpoint/Planning三层模式
    """
    if use_cognitive and ORCHESTRATOR_AVAILABLE and agent_manager and agent_manager.is_available():
        print("  [架构] 认知-记忆混合架构 (Cognitive-Memory Hybrid)")
        print("         Agent(UI-TARS)思考 + Playbook执行 + Evolution学习")
        from core.orchestrator import Orchestrator
        orch = Orchestrator(executor, agent_manager, playbook_mgr, metrics)
        asyncio.get_event_loop().run_until_complete(orch.setup())
        return orch
    else:
        if use_cognitive:
            if not ORCHESTRATOR_AVAILABLE:
                print("  [架构] Orchestrator模块未安装，使用经典SmartDispatcher")
            elif not agent_manager or not agent_manager.is_available():
                print("  [架构] Agent不可用，使用经典SmartDispatcher")
        mode_str = "认知-记忆混合" if use_cognitive else "经典三层调度"
        print(f"  [架构] SmartDispatcher ({mode_str})")
        return SmartDispatcher(
            executor=executor, llm_client=llm,
            playbook_manager=playbook_mgr, metrics_tracker=metrics,
            agent_manager=agent_manager,
        )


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

    # 创建Agent管理器（如果启用）
    agent_manager = None
    if AGENT_AVAILABLE and config.agent_enabled:
        agent_manager = AgentManager(config.to_dict())
        await agent_manager.setup()
        if agent_manager.is_available():
            print("  [Agent] Agent增强已启用")
        else:
            print("  [Agent] Agent未就绪，使用LLM降级模式")

    # 创建调度器：SmartDispatcher 或 Orchestrator（认知-记忆混合架构）
    dispatcher = _create_dispatcher(
        executor=executor, llm=llm, playbook_mgr=playbook_mgr,
        metrics=metrics, agent_manager=agent_manager,
        use_cognitive=args.cognitive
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
        # 写文章（独立判断，不与发布绑定）
        if "写文章" in args.task:
            if args.topic and not args.content:
                # LLM生成内容
                from stages.zhihu import ZhihuStage
                zhihu = ZhihuStage(executor, llm, image_gen, playbook_mgr, metrics, session_file=config.zhihu_session_file)
                title, content = await zhihu._generate_article_content(args.topic)
                if not args.title:
                    variables["title"] = title
                variables["content"] = content

            # 写文章+配图
            write_task = f"知乎写文章-{variables.get('title', '文章')[:20]}"
            result = await dispatcher.execute(write_task, "zhihu", variables)
            print_result(result)

        # 发布（独立判断，不自动包含写文章）
        if "发布" in args.task and "写文章" not in args.task:
            publish_result = await dispatcher.execute("知乎发布文章", "zhihu", variables)
            print_result(publish_result)

        # 端到端：写+配图+发布一体化任务
        if "写文章" in args.task and "发布" in args.task:
            # 如果同时要求写和发布，使用一体化端到端方法
            from stages.zhihu import ZhihuStage
            zhihu = ZhihuStage(executor, llm, image_gen, playbook_mgr, metrics, session_file=config.zhihu_session_file)
            # 确保有内容
            if not variables.get("content") and args.topic:
                title, content = await zhihu._generate_article_content(args.topic)
                if not variables.get("title"):
                    variables["title"] = title
                variables["content"] = content
            # 直接调用端到端方法
            result = await zhihu.full_task_write_and_publish(
                title=variables.get("title", ""),
                topic=args.topic or variables.get("title", ""),
            )
            print(f"\n  [端到端] 文章URL: {result.get('article_url', '')}")
            print(f"  [端到端] Token: {result['metrics']['llm_tokens_input'] + result['metrics']['llm_tokens_output']}")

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
            # 登录任务直接调用 ZhihuStage.login() 方法
            # 不走 Turbo Replay，因为登录需要条件判断（session恢复检查）
            from stages.zhihu import ZhihuStage
            zhihu = ZhihuStage(executor, llm, image_gen, playbook_mgr, metrics, session_file=config.zhihu_session_file)
            login_ok = await zhihu.login()
            if login_ok:
                print("\n  [+] 登录成功（或已自动恢复登录）")
            else:
                print("\n  [-] 登录失败")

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


async def run_wps(config, args):
    """运行WPS阶段 — EVOLVE架构。"""
    print("=" * 55)
    print("  WPS阶段 — EVOLVE架构")
    print("=" * 55)

    metrics = MetricsTracker()
    metrics.start_task(args.task, "wps")

    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)
    playbook_mgr = PlaybookManager(config.playbook_dir)

    # 桌面执行器（WPS是桌面客户端）
    executor = DesktopExecutor(metrics_tracker=metrics)
    await executor.setup()

    # 创建Agent管理器（如果启用）
    agent_manager = None
    if AGENT_AVAILABLE and config.agent_enabled:
        agent_manager = AgentManager(config.to_dict())
        await agent_manager.setup()
        if agent_manager.is_available():
            print("  [Agent] Agent增强已启用")
        else:
            print("  [Agent] Agent未就绪，使用LLM降级模式")

    # 创建调度器
    dispatcher = _create_dispatcher(
        executor=executor, llm=llm, playbook_mgr=playbook_mgr,
        metrics=metrics, agent_manager=agent_manager,
        use_cognitive=args.cognitive
    )

    variables = {}
    if args.title:
        variables["title"] = args.title
    if args.content:
        variables["content"] = args.content
    if args.topic:
        variables["topic"] = args.topic

    try:
        if "打开" in args.task:
            result = await dispatcher.execute("WPS打开", "wps", variables)
            print_result(result)
        elif "创建" in args.task or "新建" in args.task:
            result = await dispatcher.execute("WPS创建文档", "wps", variables)
            print_result(result)
        elif "编辑" in args.task or "输入" in args.task:
            result = await dispatcher.execute("WPS输入内容", "wps", variables)
            print_result(result)
        elif "保存" in args.task:
            result = await dispatcher.execute("WPS保存文档", "wps", variables)
            print_result(result)
        elif "导出" in args.task or "转换" in args.task:
            result = await dispatcher.execute("WPS导出文档", "wps", variables)
            print_result(result)
        elif "完整" in args.task or "端到端" in args.task:
            # 端到端任务：打开→创建→输入→保存→导出
            from stages.wps import WPSStage
            wps = WPSStage(executor, playbook_mgr, metrics)
            doc_type = "word"
            if "表格" in args.task or "excel" in args.task.lower():
                doc_type = "excel"
            elif "演示" in args.task or "ppt" in args.task.lower():
                doc_type = "ppt"
            result = await wps.full_task_create_and_edit(
                title=variables.get("title", "AI生成文档"),
                content=variables.get("content", ""),
                output_path=f"./output/wps_{doc_type}_{int(time.time())}.pdf",
            )
            print(f"\n  [端到端] 文档路径: {result.get('doc', {}).file_path if result.get('doc') else 'N/A'}")
            print(f"  [端到端] 导出路径: {result.get('doc', {}).export_path if result.get('doc') else 'N/A'}")
        else:
            result = await dispatcher.execute(args.task, "wps", variables)
            print_result(result)

        m = metrics.finish_task(success=True)
        if m:
            print(f"\n  📊 总Metrics:")
            print(f"     耗时: {m.duration_total:.1f}s")
            print(f"     步骤: {m.steps_success}/{m.steps_total}")
            print(f"     Token: {m.llm_tokens_input + m.llm_tokens_output}")

    except Exception as e:
        print(f"\n[-] 错误: {e}")
        import traceback
        traceback.print_exc()
    finally:
        await executor.teardown()


async def run_wechat(config, args):
    """运行微信阶段 — EVOLVE架构。"""
    print("=" * 55)
    print("  微信阶段 — EVOLVE架构")
    print("=" * 55)

    metrics = MetricsTracker()
    metrics.start_task(args.task, "wechat")

    llm = LLMClient(config.llm_api_key, config.llm_base_url, config.llm_model)
    playbook_mgr = PlaybookManager(config.playbook_dir)

    # 桌面执行器（微信是桌面客户端）
    executor = DesktopExecutor(metrics_tracker=metrics)
    await executor.setup()

    # 创建Agent管理器（如果启用）
    agent_manager = None
    if AGENT_AVAILABLE and config.agent_enabled:
        agent_manager = AgentManager(config.to_dict())
        await agent_manager.setup()
        if agent_manager.is_available():
            print("  [Agent] Agent增强已启用")
        else:
            print("  [Agent] Agent未就绪，使用LLM降级模式")

    # 创建调度器
    dispatcher = _create_dispatcher(
        executor=executor, llm=llm, playbook_mgr=playbook_mgr,
        metrics=metrics, agent_manager=agent_manager,
        use_cognitive=args.cognitive
    )

    variables = {}
    if args.account:
        variables["contact"] = args.account
    if args.message:
        variables["message"] = args.message

    try:
        if "打开" in args.task:
            result = await dispatcher.execute("微信打开", "wechat", variables)
            print_result(result)
        elif "搜索" in args.task:
            result = await dispatcher.execute("微信搜索联系人", "wechat", variables)
            print_result(result)
        elif "发送消息" in args.task or "发消息" in args.task:
            result = await dispatcher.execute("微信发送消息", "wechat", variables)
            print_result(result)
        elif "发送文件" in args.task or "发文件" in args.task:
            result = await dispatcher.execute("微信发送文件", "wechat", variables)
            print_result(result)
        elif "创建群" in args.task:
            result = await dispatcher.execute("微信创建群聊", "wechat", variables)
            print_result(result)
        elif "群发" in args.task or "批量发送" in args.task:
            # 端到端群发任务
            from stages.wechat import WeChatStage
            wechat = WeChatStage(executor, playbook_mgr, metrics)
            contacts = args.account.split(",") if "," in args.account else [args.account]
            result = await wechat.full_task_send_messages(
                contacts=contacts,
                message=args.message,
            )
            print(f"\n  [端到端] 成功发送给: {result.get('sent_to', [])}")
            print(f"  [端到端] 失败: {result.get('failed', {})}")
        else:
            result = await dispatcher.execute(args.task, "wechat", variables)
            print_result(result)

        m = metrics.finish_task(success=True)
        if m:
            print(f"\n  📊 总Metrics:")
            print(f"     耗时: {m.duration_total:.1f}s")
            print(f"     步骤: {m.steps_success}/{m.steps_total}")
            print(f"     Token: {m.llm_tokens_input + m.llm_tokens_output}")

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
        await run_wps(config, args)
    elif args.stage == "wechat":
        await run_wechat(config, args)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n用户中断")
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
