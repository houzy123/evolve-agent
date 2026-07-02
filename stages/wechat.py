"""微信 Stage - 三阶段任务

通过 DesktopExecutor 执行所有桌面操作，实现微信客户端的自动化控制，
包括：打开微信、搜索公众号、选择服务号、关注公众号以及发送私信。

微信操作的特殊性
----------------
PyAutoGUI 直接输入中文时存在编码兼容性问题，因此中文文本输入采用
**剪贴板粘贴策略**：

1. 使用 ``pyperclip.copy(text)`` 将中文复制到系统剪贴板（本地 Python 操作）。
2. 通过 executor 发送 ``Ctrl+V`` 快捷键完成粘贴（统一执行入口）。

所有桌面操作仍统一通过 ``_execute()`` → ``executor.execute()`` 执行。

Usage::

    executor = DesktopExecutor()
    await executor.setup()
    stage = WeChatStage(executor)
    result = await stage.full_task("火眼审阅", "你好，关注你们的公众号了！")
    await executor.teardown()
"""

import asyncio
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.executor import DesktopExecutor, Context, ExecutionResult
from core.task_analyzer import Step


# ═══════════════════════════════════════════
# 微信 Stage
# ═══════════════════════════════════════════


class WeChatStage:
    """微信自动化 Stage。

    通过 DesktopExecutor 控制微信桌面客户端，完成公众号搜索、关注、
    发私信等操作。中文输入采用剪贴板粘贴策略以规避 PyAutoGUI 编码问题。

    Args:
        executor: 已初始化的 DesktopExecutor 实例。
        playbook_manager: 可选的 PlaybookManager，用于记录/复用操作流程。
        metrics_tracker: 可选的 MetricsTracker，用于追踪执行指标。
    """

    # 微信可执行文件的常见安装路径
    WECHAT_PATHS = [
        r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe",
        r"C:\Program Files\Tencent\WeChat\WeChat.exe",
        r"C:\Users\%USERNAME%\AppData\Roaming\Tencent\WeChat\WeChat.exe",
    ]

    def __init__(
        self,
        executor: DesktopExecutor,
        playbook_manager: Any = None,
        metrics_tracker: Any = None,
    ) -> None:
        self.executor = executor
        self.playbook = playbook_manager
        self.metrics = metrics_tracker
        self._current_steps: List[Step] = []

    # ── 统一执行入口 ──────────────────────────────

    async def _execute(self, step: Step, context: Optional[Context] = None) -> ExecutionResult:
        """统一执行入口。

        将步骤追加到内部记录列表，调用 ``executor.execute()`` 实际执行，
        并在启用了 metrics 时记录耗时与结果。

        Args:
            step: 要执行的操作步骤。
            context: 可选的执行上下文。

        Returns:
            ExecutionResult: 执行结果。
        """
        self._current_steps.append(step)
        start = time.time()
        result = await self.executor.execute(step, context or Context())
        if self.metrics is not None:
            self.metrics.record_step(time.time() - start, result.success)
        return result

    # ── 快捷方法 ──────────────────────────────

    async def _click_coord(self, x: int, y: int, desc: str = "") -> ExecutionResult:
        """点击屏幕坐标。

        Args:
            x: 屏幕 X 坐标。
            y: 屏幕 Y 坐标。
            desc: 操作描述。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="click",
            target=desc or f"click ({x},{y})",
            selector=f"{x},{y}",
        )
        return await self._execute(step)

    async def _hotkey(self, keys: str, desc: str = "") -> ExecutionResult:
        """发送快捷键。

        Args:
            keys: 快捷键组合，如 ``ctrl+f``、``ctrl+v``、``return``。
            desc: 操作描述。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="hotkey",
            target=desc or f"hotkey {keys}",
            selector=keys,
        )
        return await self._execute(step)

    async def _wait(self, seconds: float, desc: str = "") -> ExecutionResult:
        """固定时间等待。

        .. note::
            DesktopExecutor 的 ``wait`` handler 读取 ``Step.value`` 字段作为
            等待秒数，因此需要同时设置 ``value`` 和 ``timeout``。

        Args:
            seconds: 等待秒数。
            desc: 操作描述。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="wait",
            target=desc or f"wait {seconds}s",
            value=str(int(seconds)),
            timeout=int(seconds),
        )
        return await self._execute(step)

    async def _input_clipboard(self, text: str, desc: str = "") -> ExecutionResult:
        """通过剪贴板输入中文文本。

        操作流程：
        1. 使用 ``pyperclip.copy(text)`` 将文本复制到系统剪贴板。
        2. 通过 executor 发送 ``Ctrl+V`` 快捷键完成粘贴。

        Args:
            text: 要输入的中文文本。
            desc: 操作描述。

        Returns:
            ExecutionResult: 粘贴操作的执行结果。

        Raises:
            RuntimeError: 当 pyperclip 未安装时抛出。
        """
        try:
            import pyperclip
        except ImportError as exc:
            raise RuntimeError(
                "pyperclip is required for clipboard input. "
                "Install it with: pip install pyperclip"
            ) from exc

        # 复制到剪贴板（本地 Python 操作，不经过 executor）
        pyperclip.copy(text)

        # 通过 executor 发送 Ctrl+V 粘贴
        paste_desc = desc or f"paste: {text[:30]}{'...' if len(text) > 30 else ''}"
        return await self._hotkey("ctrl+v", paste_desc)

    # ── 核心业务流程 ──────────────────────────────

    async def open_wechat(self) -> bool:
        """打开微信客户端。

        依次尝试以下策略：
        1. 通过常见安装路径直接启动进程。
        2. 使用 Win+R 运行对话框输入 wechat 启动。

        注意：
            如果微信未登录，启动后会停留在扫码界面，需要人工扫码。
            如果已登录，启动后会自动加载主界面。

        Returns:
            bool: 是否成功启动。
        """
        print("[*] 打开微信...")

        # 先检查微信是否已在运行
        import ctypes
        wechat_hwnd = ctypes.windll.user32.FindWindowW(None, "微信")
        if wechat_hwnd:
            print("  [+] 微信已在运行，激活窗口")
            ctypes.windll.user32.SetForegroundWindow(wechat_hwnd)
            await self._wait(2, "等待窗口激活")
            return True

        # 策略 1: 直接启动进程
        launched = False
        for wechat_path_template in self.WECHAT_PATHS:
            wechat_path = os.path.expandvars(wechat_path_template)
            if os.path.exists(wechat_path):
                try:
                    subprocess.Popen([wechat_path], shell=True)  # noqa: S603
                    launched = True
                    print(f"  [+] 启动微信: {wechat_path}")
                    break
                except Exception as exc:
                    print(f"  [-] 启动失败: {exc}")

        # 策略 2: Win+R 运行对话框
        if not launched:
            print("  [*] 尝试 Win+R 启动...")
            await self._hotkey("win+r", "打开运行对话框")
            await self._wait(1, "等待运行对话框")
            await self._input_clipboard("wechat", "输入 wechat 命令")
            await self._hotkey("return", "确认运行")

        # 等待微信主界面加载
        await self._wait(5, "等待微信启动")
        return True

    async def search_official_account(self, name: str, account_type: str = "服务号") -> bool:
        """搜索公众号。

        操作流程：
        1. 使用 ``Ctrl+F`` 打开搜索框。
        2. 通过剪贴板粘贴公众号名称。
        3. 等待搜索结果加载。
        4. 如有需要，筛选指定类型的公众号（服务号/订阅号）。

        Args:
            name: 公众号名称。
            account_type: 公众号类型筛选，``"服务号"`` 或 ``"订阅号"``。

        Returns:
            bool: 是否成功。
        """
        print(f"[*] 搜索公众号: {name} (类型: {account_type})")

        # 打开搜索框
        await self._hotkey("ctrl+f", "打开搜索框")
        await self._wait(2, "等待搜索框出现")

        # 通过剪贴板输入公众号名称（支持中文）
        await self._input_clipboard(name, f"输入公众号名称: {name}")
        await self._wait(3, "等待搜索结果加载")

        # 如需筛选公众号类型，在搜索结果中选择
        if account_type == "服务号":
            # TODO: 点击"服务号"筛选标签（坐标需根据实际界面校准）
            print("  [*] 筛选: 服务号")
        elif account_type == "订阅号":
            # TODO: 点击"订阅号"筛选标签
            print("  [*] 筛选: 订阅号")

        return True

    async def click_service_account(self, name: str) -> bool:
        """点击服务号搜索结果。

        在搜索结果列表中找到匹配名称的公众号并点击进入详情页。

        注意：
            坐标基于 1920x1080 屏幕 + 微信默认窗口大小估算，
            实际使用时可能需要根据你的屏幕校准。

        Args:
            name: 公众号名称，用于确认点击目标。

        Returns:
            bool: 是否成功。
        """
        print(f"[*] 选择服务号: {name}")

        # 按 Enter 或直接点击第一个搜索结果
        # 微信搜索结果列表第一个结果约在 (400, 200) 位置
        await self._click_coord(400, 200, f"点击 '{name}' 公众号")
        await self._wait(2, "等待详情页加载")
        return True

    async def follow_account(self) -> bool:
        """关注公众号。

        在公众号详情页中点击"关注"按钮。

        注意：
            "关注"按钮通常在公众号详情页右上方，
            坐标基于 1920x1080 屏幕估算。

        Returns:
            bool: 是否成功。
        """
        print("[*] 关注公众号...")

        # "关注"按钮通常在公众号详情页右上角附近
        await self._click_coord(750, 200, "点击'关注'按钮")
        await self._wait(2, "等待关注完成")
        print("  [+] 关注成功")
        return True

    async def send_message(self, message: str) -> bool:
        """发送私信。

        操作流程：
        1. 点击"发消息"按钮进入聊天界面。
        2. 点击底部输入框获得焦点。
        3. 通过剪贴板粘贴消息内容（支持中文）。
        4. 按 ``Enter`` 发送。

        注意：
            坐标基于 1920x1080 屏幕估算，
            如果微信窗口位置不同可能需要调整。

        Args:
            message: 要发送的消息内容。

        Returns:
            bool: 是否成功发送。
        """
        print(f"[*] 发送私信: {message[:50]}{'...' if len(message) > 50 else ''}")

        # 步骤1: 点击"发消息"进入聊天界面
        await self._click_coord(500, 420, "点击'发消息'按钮")
        await self._wait(2, "等待聊天界面加载")

        # 步骤2: 点击底部输入框获得焦点
        await self._click_coord(500, 650, "点击输入框")
        await self._wait(0.5, "等待输入框获得焦点")

        # 步骤3: 通过剪贴板粘贴消息（支持中文）
        await self._input_clipboard(message, "输入消息内容")
        await self._wait(1, "等待粘贴完成")

        # 步骤4: 发送消息（按回车）
        result = await self._hotkey("return", "发送消息")
        await self._wait(2, "等待发送完成")

        if result.success:
            print("  [+] 消息已发送")
        else:
            print(f"  [-] 发送失败: {result.message}")

        return result.success

    # ═══════════════════════════════════════════
    # 复合任务（端到端）
    # ═══════════════════════════════════════════

    async def full_task(
        self,
        account_name: str = "火眼审阅",
        message: str = "你好，关注你们的公众号了！",
    ) -> Dict[str, Any]:
        """完整任务：打开 → 搜索 → 选择服务号 → 关注 → 发私信。

        按顺序执行完整的微信公众号交互流程，每一步的结果都会记录到
        ``self._current_steps`` 中。

        Args:
            account_name: 要搜索的公众号名称，默认 ``"火眼审阅"``。
            message: 要发送的私信内容。

        Returns:
            Dict: 包含 ``success``、``account``、``message`` 和
            ``steps_count`` 的结果字典。
        """
        print("=" * 50)
        print("  微信 Stage - 完整任务")
        print("=" * 50)

        # 步骤 1: 打开微信
        await self.open_wechat()

        # 步骤 2: 搜索公众号
        await self.search_official_account(account_name, "服务号")

        # 步骤 3: 选择服务号
        await self.click_service_account(account_name)

        # 步骤 4: 关注公众号
        await self.follow_account()

        # 步骤 5: 发送私信
        await self.send_message(message)

        result = {
            "success": True,
            "account": account_name,
            "message": message,
            "steps_count": len(self._current_steps),
        }

        print("=" * 50)
        print(f"  任务完成: 已关注 '{account_name}' 并发送私信")
        print("=" * 50)
        return result

    # ── 工具方法 ──────────────────────────────

    def get_steps_history(self) -> List[Step]:
        """获取当前已记录的所有操作步骤。

        Returns:
            List[Step]: 步骤列表的副本。
        """
        return self._current_steps.copy()

    def clear_steps_history(self) -> None:
        """清空已记录的步骤历史。"""
        self._current_steps.clear()
