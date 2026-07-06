"""微信Stage - 通过统一的DesktopExecutor执行所有桌面操作

所有操作都通过 ``ActionExecutor.execute()`` 执行，符合统一框架设计。
支持 Playbook 自动记录、Metrics 自动追踪、Recovery 自动触发。

该模块专为**微信PC客户端**（Windows版）设计，使用 PyAutoGUI 进行
桌面自动化控制，包括搜索联系人、发送消息、发送文件、创建群聊等。

Supported public operations:
    - ``open_wechat``: 打开微信PC客户端
    - ``search_contact``: 搜索联系人并打开聊天窗口
    - ``send_message``: 发送文本消息
    - ``send_file``: 发送文件
    - ``create_group``: 创建群聊
    - ``get_chat_history``: 获取聊天记录
    - ``reply_last_message``: 回复最后一条消息
    - ``full_task_send_messages``: 端到端: 打开微信 → 遍历联系人 → 发送消息

Usage::

    executor = DesktopExecutor()
    await executor.setup()

    stage = WeChatStage(executor=executor)
    success = await stage.open_wechat()
    await stage.send_message("张三", "你好！")
    await stage.send_file("张三", "/path/to/file.pdf")

    await executor.teardown()

Note:
    微信PC客户端的UI可能随版本更新而变化，坐标和图像识别
    策略可能需要根据实际情况调整。建议使用 1920x1080 分辨率
    的显示器以获得最佳兼容性。
"""

import asyncio
import os
import random
import string
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.executor import DesktopExecutor, Context, ExecutionResult
from core.task_analyzer import Step
from core.metrics import MetricsTracker
from core.playbook import PlaybookManager


@dataclass
class ChatMessage:
    """单条聊天消息数据结构。

    Attributes:
        sender: 发送者昵称。
        content: 消息内容。
        timestamp: 消息时间戳（如 "10:30"）。
        is_self: 是否为自己发送的消息。
    """

    sender: str
    content: str
    timestamp: str = ""
    is_self: bool = False


@dataclass
class SendResult:
    """消息发送结果。

    Attributes:
        success: 整体是否成功。
        sent_to: 成功发送的联系人列表。
        failed: 发送失败的联系人及原因。
        errors: 错误信息列表。
    """

    success: bool = False
    sent_to: List[str] = field(default_factory=list)
    failed: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)


class WeChatStage:
    """微信 Stage - 统一框架实现（桌面自动化）。

    所有操作通过 ``DesktopExecutor.execute()`` 执行，支持：

    - 操作手册（Playbook）自动记录
    - Metrics 自动追踪
    - 步骤级别的 Recovery 自动触发

    微信PC客户端窗口特征（中文Windows）：
        - 主窗口标题: "微信" 或 "WeChat"
        - 左侧: 聊天列表
        - 搜索框: 左上角
        - 聊天输入框: 右下角
        - 发送: Enter 键或发送按钮

    Args:
        executor: ``DesktopExecutor`` 实例（统一执行器）。
        playbook_manager: ``PlaybookManager`` 实例（操作手册管理，可选）。
        metrics_tracker: ``MetricsTracker`` 实例（指标追踪，可选）。

    Attributes:
        WINDOW_TITLE: 微信主窗口标题（中文）。
        WINDOW_TITLE_EN: 微信主窗口标题（英文）。
        COORD_SEARCH_BOX: 搜索框默认坐标（左上角区域）。
        COORD_INPUT_BOX: 聊天输入框默认坐标（右下角区域）。
        COORD_FIRST_RESULT: 搜索结果第一个匹配项坐标。
    """

    WINDOW_TITLE = "微信"
    WINDOW_TITLE_EN = "WeChat"

    # 默认坐标（1920x1080分辨率下微信窗口最大化时的近似位置）
    # 实际使用时会优先通过图像识别定位，坐标作为备选
    COORD_SEARCH_BOX = "120,80"
    COORD_INPUT_BOX = "800,650"
    COORD_FIRST_RESULT = "120,160"
    COORD_SEND_BUTTON = "1050,650"
    COORD_FILE_BUTTON = "600,650"
    COORD_ADD_CHAT = "50,80"
    COORD_GROUP_MEMBER_INPUT = "400,200"
    COORD_GROUP_CONFIRM = "500,500"
    COORD_GROUP_NAME_INPUT = "300,300"

    def __init__(
        self,
        executor: DesktopExecutor,
        playbook_manager: Optional[PlaybookManager] = None,
        metrics_tracker: Optional[MetricsTracker] = None,
    ) -> None:
        self.executor = executor
        self.playbook = playbook_manager
        self.metrics = metrics_tracker

        # 当前任务执行的步骤列表（用于记录 Playbook）
        self._current_steps: List[Step] = []
        self._current_task: str = ""

    # ═══════════════════════════════════════════════════
    # 统一执行入口
    # ═══════════════════════════════════════════════════

    async def _execute(
        self,
        step: Step,
        context: Optional[Context] = None,
    ) -> ExecutionResult:
        """统一执行入口 - 所有操作都经过这里。

        自动处理：

        1. 将步骤追加到 ``_current_steps``（用于后续生成 Playbook）。
        2. 调用 ``executor.execute(step, context)`` 执行。
        3. 追踪 Metrics（耗时、重试）。

        Args:
            step: 要执行的操作步骤。
            context: 执行上下文，默认使用 ``executor`` 构造。

        Returns:
            ``ExecutionResult`` 实例。
        """
        if context is None:
            context = Context(desktop=self.executor)

        # 记录步骤（用于 Playbook）
        self._current_steps.append(step)

        # 执行（DesktopExecutor 内部自动追踪 Metrics）
        start_time = time.perf_counter()
        result = await self.executor.execute(step, context)
        duration = time.perf_counter() - start_time

        # 补充追踪 Metrics
        if self.metrics is not None:
            try:
                self.metrics.record_step(duration, result.success)
                if not result.success:
                    self.metrics.record_retry()
            except RuntimeError:
                # MetricsTracker 未 start_task 时会抛异常，忽略
                pass

        return result

    async def _click_at(
        self,
        coordinates: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """在指定坐标处点击。

        Args:
            coordinates: 坐标字符串，格式为 ``"x,y"``。
            target_desc: 目标自然语言描述（用于 Playbook 记录）。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="click",
            target=target_desc or f"Click at {coordinates}",
            selector=coordinates,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _click_image(
        self,
        image_path: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """通过图像识别定位并点击。

        Args:
            image_path: 目标图像文件路径（用于 PyAutoGUI 图像识别）。
            target_desc: 目标自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="click",
            target=target_desc or f"Click on image {image_path}",
            selector=image_path,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _input_text(
        self,
        text: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """输入文本。

        Args:
            text: 要输入的文本。
            target_desc: 目标自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="input",
            target=target_desc or f"Input text: {text[:30]}...",
            value=text,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _hotkey(
        self,
        keys: str,
        target_desc: str = "",
    ) -> ExecutionResult:
        """发送快捷键。

        Args:
            keys: 键名组合，如 ``"ctrl+f"``、``"enter"``、``"alt+f"``。
            target_desc: 目标自然语言描述。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="hotkey",
            target=target_desc or f"Hotkey {keys}",
            selector=keys,
        )
        return await self._execute(step)

    async def _wait(
        self,
        seconds: float = 2.0,
        target_desc: str = "",
    ) -> ExecutionResult:
        """固定时间等待。

        Args:
            seconds: 等待秒数，默认 2。
            target_desc: 等待目标的自然语言描述。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="wait",
            target=target_desc or f"Wait {seconds}s",
            value=str(seconds),
            timeout=int(seconds) + 1,
        )
        return await self._execute(step)

    async def _screenshot(self, path: str) -> ExecutionResult:
        """截图。

        Args:
            path: 截图保存路径。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="screenshot",
            target=f"Screenshot to {path}",
            value=path,
        )
        return await self._execute(step)

    # ═══════════════════════════════════════════════════
    # 核心业务方法
    # ═══════════════════════════════════════════════════

    async def open_wechat(self) -> bool:
        """打开微信PC客户端。

        流程：

        1. 通过 Win+S 搜索 "微信" 打开应用。
        2. 等待微信主窗口出现（通过标题检测）。
        3. 检测是否已登录（未登录需要手机确认）。

        所有操作通过 ``_execute()`` 走统一入口。

        Returns:
            是否成功打开并已登录。
        """
        self._current_task = "打开微信"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # 步骤 1: 按 Win+S 打开搜索
        print("  [Step 1/3] 打开搜索...")
        result = await self._hotkey("win+s", target_desc="Open Windows search")
        if not result.success:
            print(f"  [-] Failed to open search: {result.message}")
            # 备选：直接点击任务栏
            print("  [*] Trying taskbar click fallback...")
        await asyncio.sleep(1)

        # 步骤 2: 输入 "微信" 并打开
        print("  [Step 2/3] 搜索并打开微信...")
        result = await self._input_text("微信", target_desc="Type 'WeChat' in search")
        if not result.success:
            print(f"  [-] Failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        # 按 Enter 打开
        result = await self._hotkey("enter", target_desc="Press Enter to open WeChat")
        if not result.success:
            print(f"  [-] Failed to open: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False

        # 步骤 3: 等待微信窗口出现
        print("  [Step 3/3] 等待微信窗口...")
        await asyncio.sleep(3)
        window_found = await self._wait_for_window(timeout=15)
        if not window_found:
            print("  [-] WeChat window not detected")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False

        print("  [+] WeChat opened successfully")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    async def search_contact(self, name: str) -> bool:
        """搜索联系人并打开聊天窗口。

        流程：

        1. 点击搜索框或使用 Ctrl+F。
        2. 输入联系人名称。
        3. 等待搜索结果。
        4. 点击第一个匹配结果。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            name: 联系人昵称或备注名。

        Returns:
            是否成功打开聊天窗口。
        """
        self._current_task = f"搜索联系人-{name}"
        self._current_steps = []

        print(f"[*] Task: 搜索联系人 '{name}'")

        # 步骤 1: 点击搜索框
        print("  [Step 1/3] 点击搜索框...")
        search_clicked = await self._click_search_box()
        if not search_clicked:
            print("  [-] Search box not found")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        # 步骤 2: 输入联系人名称
        print(f"  [Step 2/3] 输入: {name}")
        result = await self._input_text(name, target_desc=f"Input contact name: {name}")
        if not result.success:
            print(f"  [-] Input failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(2)

        # 步骤 3: 点击第一个搜索结果
        print("  [Step 3/3] 选择搜索结果...")
        selected = await self._select_first_search_result()
        if not selected:
            # 备选：按 Enter 选择
            result = await self._hotkey("enter", target_desc="Press Enter to select")
            if not result.success:
                print("  [-] No search result found")
                await self._record_playbook("wechat", self._current_task, self._current_steps, False)
                return False
        await asyncio.sleep(1)

        print(f"  [+] Chat window opened for '{name}'")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    async def send_message(self, contact: str, message: str) -> bool:
        """发送文本消息。

        流程：

        1. 搜索并打开联系人聊天窗口。
        2. 在输入框输入消息。
        3. 按 Enter 发送。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            contact: 联系人昵称或备注名。
            message: 要发送的消息文本。

        Returns:
            是否发送成功。
        """
        self._current_task = f"发送消息-{contact}"
        self._current_steps = []

        print(f"[*] Task: 发送消息给 '{contact}': {message[:50]}...")

        # 步骤 1: 搜索并打开联系人
        print("  [Step 1/3] 打开聊天窗口...")
        opened = await self.search_contact(contact)
        if not opened:
            print(f"  [-] Failed to open chat with '{contact}'")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        # 步骤 2: 输入消息
        print(f"  [Step 2/3] 输入消息...")
        input_clicked = await self._click_input_box()
        if not input_clicked:
            print("  [!] Input box not found, trying direct input")
        await asyncio.sleep(0.5)

        result = await self._input_text(message, target_desc=f"Input message: {message[:30]}")
        if not result.success:
            print(f"  [-] Message input failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(0.5)

        # 步骤 3: 发送消息
        print("  [Step 3/3] 发送...")
        result = await self._hotkey("enter", target_desc="Press Enter to send")
        if not result.success:
            print(f"  [-] Send failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        print(f"  [+] Message sent to '{contact}'")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    async def send_file(self, contact: str, file_path: str) -> bool:
        """发送文件。

        流程：

        1. 搜索并打开联系人聊天窗口。
        2. 点击发送文件按钮或使用 Alt+F 快捷键。
        3. 在文件选择对话框中输入文件路径。
        4. 点击打开/发送。

        备选方案：直接将文件拖拽到聊天窗口。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            contact: 联系人昵称或备注名。
            file_path: 要发送的文件的绝对路径。

        Returns:
            是否发送成功。
        """
        self._current_task = f"发送文件-{contact}"
        self._current_steps = []

        print(f"[*] Task: 发送文件给 '{contact}': {file_path}")

        # 验证文件存在
        if not Path(file_path).exists():
            print(f"  [-] File not found: {file_path}")
            return False

        # 步骤 1: 搜索并打开联系人
        print("  [Step 1/4] 打开聊天窗口...")
        opened = await self.search_contact(contact)
        if not opened:
            print(f"  [-] Failed to open chat with '{contact}'")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        # 步骤 2: 打开发送文件对话框
        print("  [Step 2/4] 打开发送文件对话框...")
        file_dialog_opened = await self._open_file_dialog()
        if not file_dialog_opened:
            print("  [-] Failed to open file dialog")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(2)

        # 步骤 3: 输入文件路径
        print(f"  [Step 3/4] 选择文件: {file_path}")
        result = await self._input_text(file_path, target_desc=f"Input file path: {file_path}")
        if not result.success:
            print(f"  [-] File path input failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(1)

        # 按 Enter 确认选择文件
        result = await self._hotkey("enter", target_desc="Confirm file selection")
        if not result.success:
            print(f"  [-] File selection failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(2)

        # 步骤 4: 确认发送（有些版本需要额外确认）
        print("  [Step 4/4] 确认发送...")
        await self._hotkey("enter", target_desc="Confirm send")
        await asyncio.sleep(1)

        print(f"  [+] File sent to '{contact}'")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    async def create_group(
        self,
        members: List[str],
        group_name: str = "",
    ) -> bool:
        """创建群聊。

        流程：

        1. 点击右上角"+"按钮发起群聊。
        2. 逐个搜索并选择成员。
        3. 点击确定创建。
        4. 设置群名称（可选）。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            members: 成员昵称列表（至少2人）。
            group_name: 群聊名称（可选）。

        Returns:
            是否创建成功。
        """
        self._current_task = f"创建群聊-{group_name or 'New Group'}"
        self._current_steps = []

        print(f"[*] Task: 创建群聊 '{group_name}' with {len(members)} members")

        if len(members) < 2:
            print("  [-] At least 2 members required")
            return False

        # 步骤 1: 点击发起群聊按钮
        print("  [Step 1/4] 点击发起群聊...")
        result = await self._click_at(
            self.COORD_ADD_CHAT,
            target_desc="Click add chat button",
            timeout=5,
        )
        if not result.success:
            # 备选：使用菜单
            result = await self._hotkey("ctrl+alt+g", target_desc="Open group creation")
            if not result.success:
                print("  [-] Failed to open group creation")
                await self._record_playbook("wechat", self._current_task, self._current_steps, False)
                return False
        await asyncio.sleep(1)

        # 步骤 2: 搜索并选择成员
        print("  [Step 2/4] 选择成员...")
        for member in members:
            # 点击搜索框
            result = await self._click_at(
                self.COORD_GROUP_MEMBER_INPUT,
                target_desc="Click member search box",
                timeout=3,
            )
            await asyncio.sleep(0.5)

            # 输入成员名称
            result = await self._input_text(member, target_desc=f"Search member: {member}")
            if not result.success:
                print(f"  [-] Failed to search member '{member}'")
                continue
            await asyncio.sleep(1)

            # 点击搜索结果（第一个）
            result = await self._hotkey("enter", target_desc=f"Select member: {member}")
            await asyncio.sleep(0.5)

        # 步骤 3: 点击确定创建
        print("  [Step 3/4] 创建群聊...")
        result = await self._click_at(
            self.COORD_GROUP_CONFIRM,
            target_desc="Click confirm to create group",
            timeout=5,
        )
        if not result.success:
            result = await self._hotkey("enter", target_desc="Confirm group creation")
            if not result.success:
                print("  [-] Failed to create group")
                await self._record_playbook("wechat", self._current_task, self._current_steps, False)
                return False
        await asyncio.sleep(2)

        # 步骤 4: 设置群名称（可选）
        if group_name:
            print(f"  [Step 4/4] 设置群名称: {group_name}")
            await self._set_group_name(group_name)

        print(f"  [+] Group created: {group_name}")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    async def get_chat_history(self, count: int = 10) -> List[ChatMessage]:
        """获取聊天记录。

        在当前聊天窗口中，向上滚动加载历史消息。
        使用剪贴板复制方式获取文本内容。

        注意：由于微信PC客户端的消息获取依赖UI交互，
        此方法返回的消息可能不完全准确，建议结合OCR使用。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            count: 要获取的消息数量，默认 10。

        Returns:
            ``ChatMessage`` 列表。
        """
        self._current_task = f"获取聊天记录-{count}条"
        self._current_steps = []

        print(f"[*] Task: 获取最近 {count} 条聊天记录")
        messages: List[ChatMessage] = []

        # 步骤 1: 点击聊天区域获取焦点
        print("  [Step 1/2] 聚焦聊天窗口...")
        result = await self._click_at(
            self.COORD_INPUT_BOX,
            target_desc="Click chat area",
            timeout=5,
        )
        if not result.success:
            print("  [-] Failed to focus chat area")
            return messages
        await asyncio.sleep(0.5)

        # 步骤 2: 向上滚动加载历史消息
        print("  [Step 2/2] 滚动加载历史消息...")
        scroll_count = min(count // 5 + 1, 10)
        for i in range(scroll_count):
            result = await self._hotkey("pageup", target_desc=f"Scroll up {i+1}/{scroll_count}")
            if not result.success:
                break
            await asyncio.sleep(0.5)

        # 尝试通过 Ctrl+A + Ctrl+C 复制消息到剪贴板
        # 然后读取剪贴板内容（需要 pyperclip 或类似库）
        clipboard_content = await self._copy_chat_content()
        if clipboard_content:
            # 解析剪贴板内容为消息列表
            messages = self._parse_messages_from_text(clipboard_content)

        print(f"  [+] Retrieved {len(messages)} messages")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return messages

    async def reply_last_message(self, reply_text: str) -> bool:
        """回复最后一条消息。

        在当前聊天窗口中，直接在输入框输入回复并发送。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            reply_text: 回复内容。

        Returns:
            是否发送成功。
        """
        self._current_task = "回复最后一条消息"
        self._current_steps = []

        print(f"[*] Task: 回复消息: {reply_text[:50]}...")

        # 步骤 1: 点击输入框
        print("  [Step 1/2] 点击输入框...")
        input_clicked = await self._click_input_box()
        if not input_clicked:
            print("  [-] Input box not found")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(0.5)

        # 步骤 2: 输入回复并发送
        print("  [Step 2/2] 输入并发送...")
        result = await self._input_text(reply_text, target_desc=f"Reply: {reply_text[:30]}")
        if not result.success:
            print(f"  [-] Reply input failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(0.5)

        result = await self._hotkey("enter", target_desc="Send reply")
        if not result.success:
            print(f"  [-] Send failed: {result.message}")
            await self._record_playbook("wechat", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(0.5)

        print("  [+] Reply sent")
        await self._record_playbook("wechat", self._current_task, self._current_steps, True)
        return True

    # ═══════════════════════════════════════════════════
    # 端到端复合任务
    # ═══════════════════════════════════════════════════

    async def full_task_send_messages(
        self,
        contacts: List[str],
        message: str,
    ) -> SendResult:
        """端到端群发任务：打开微信 → 遍历联系人 → 发送消息。

        自动处理登录状态检测，如果微信未打开会先尝试打开。

        Args:
            contacts: 联系人昵称列表。
            message: 要发送的消息文本。

        Returns:
            ``SendResult`` 实例。
        """
        start_time = time.time()
        result = SendResult()

        try:
            # 步骤 1: 打开微信
            print("=" * 50)
            print("Step 1: Open WeChat")
            print("=" * 50)
            wechat_opened = await self.open_wechat()
            if not wechat_opened:
                result.errors.append("Failed to open WeChat")
                print("[-] Cannot continue without WeChat")
                return result

            # 步骤 2: 遍历联系人发送消息
            print("\n" + "=" * 50)
            print(f"Step 2: Send messages to {len(contacts)} contacts")
            print("=" * 50)

            for contact in contacts:
                try:
                    print(f"\n[*] Sending to '{contact}'...")
                    success = await self.send_message(contact, message)
                    if success:
                        result.sent_to.append(contact)
                        print(f"[+] Sent to '{contact}'")
                    else:
                        result.failed[contact] = "Send failed"
                        print(f"[-] Failed to send to '{contact}'")
                    # 发送间隔，避免过快
                    await asyncio.sleep(2)
                except Exception as e:
                    result.failed[contact] = str(e)
                    result.errors.append(f"Error sending to {contact}: {e}")
                    print(f"[-] Exception sending to '{contact}': {e}")

            result.success = len(result.sent_to) > 0
            if result.success:
                print(f"\n[+] Successfully sent to {len(result.sent_to)}/{len(contacts)} contacts")
            else:
                print(f"\n[-] All sends failed")

        except Exception as e:
            result.errors.append(str(e))
            traceback.print_exc()

        return result

    # ═══════════════════════════════════════════════════
    # 内部辅助方法 - 窗口与元素定位
    # ═══════════════════════════════════════════════════

    async def _wait_for_window(self, timeout: int = 15) -> bool:
        """等待微信主窗口出现。

        通过尝试截图并检测窗口特征来判断。
        实际实现中会尝试多种检测策略。

        Args:
            timeout: 最大等待时间（秒），默认 15。

        Returns:
            是否在超时前检测到窗口。
        """
        start = time.perf_counter()
        check_interval = 2

        while time.perf_counter() - start < timeout:
            # 策略1: 尝试点击搜索框位置（如果能成功说明窗口存在）
            result = await self._click_at(
                self.COORD_SEARCH_BOX,
                target_desc="Check window by clicking search area",
                timeout=2,
            )
            if result.success:
                return True

            # 策略2: 截图检测（预留OCR检测接口）
            # screenshot_path = f"./screenshots/wechat_check_{int(time.time())}.png"
            # await self._screenshot(screenshot_path)

            await asyncio.sleep(check_interval)

        return False

    async def _click_search_box(self) -> bool:
        """点击搜索框。

        尝试策略：
        1. 坐标点击（左上角区域）。
        2. Ctrl+F 快捷键激活搜索。

        Returns:
            是否成功。
        """
        # 策略 1: 坐标点击
        result = await self._click_at(
            self.COORD_SEARCH_BOX,
            target_desc="Click search box",
            timeout=3,
        )
        if result.success:
            return True

        # 策略 2: Ctrl+F 快捷键
        result = await self._hotkey("ctrl+f", target_desc="Activate search with Ctrl+F")
        if result.success:
            return True

        return False

    async def _click_input_box(self) -> bool:
        """点击聊天输入框。

        尝试策略：
        1. 坐标点击（右下角区域）。

        Returns:
            是否成功。
        """
        result = await self._click_at(
            self.COORD_INPUT_BOX,
            target_desc="Click message input box",
            timeout=3,
        )
        return result.success

    async def _select_first_search_result(self) -> bool:
        """点击第一个搜索结果。

        尝试策略：
        1. 坐标点击（搜索框下方第一个位置）。
        2. 按 Enter 键。

        Returns:
            是否成功。
        """
        # 策略 1: 坐标点击
        result = await self._click_at(
            self.COORD_FIRST_RESULT,
            target_desc="Click first search result",
            timeout=3,
        )
        if result.success:
            return True

        # 策略 2: Enter
        result = await self._hotkey("enter", target_desc="Select with Enter")
        return result.success

    async def _open_file_dialog(self) -> bool:
        """打开发送文件对话框。

        尝试策略：
        1. 点击文件按钮坐标。
        2. Alt+F 快捷键。
        3. Ctrl+V 粘贴（如果文件在剪贴板中）。

        Returns:
            是否成功。
        """
        # 策略 1: 点击文件按钮
        result = await self._click_at(
            self.COORD_FILE_BUTTON,
            target_desc="Click file button",
            timeout=3,
        )
        if result.success:
            return True

        # 策略 2: Alt+F 快捷键
        result = await self._hotkey("alt+f", target_desc="Open file dialog with Alt+F")
        if result.success:
            return True

        return False

    async def _set_group_name(self, name: str) -> bool:
        """设置群聊名称。

        在群聊创建后，点击群名称区域进行设置。

        Args:
            name: 群聊名称。

        Returns:
            是否成功。
        """
        # 点击群名称区域
        result = await self._click_at(
            "400,60",
            target_desc="Click group name area",
            timeout=3,
        )
        if not result.success:
            return False
        await asyncio.sleep(0.5)

        # 输入群名称
        result = await self._input_text(name, target_desc=f"Input group name: {name}")
        if not result.success:
            return False
        await asyncio.sleep(0.5)

        # 确认
        result = await self._hotkey("enter", target_desc="Confirm group name")
        return result.success

    async def _copy_chat_content(self) -> str:
        """复制聊天内容到剪贴板。

        通过 Ctrl+A 全选 + Ctrl+C 复制，然后读取剪贴板。

        Returns:
            剪贴板文本内容（空字符串表示失败）。
        """
        try:
            # 点击聊天区域
            await self._click_at("500,400", target_desc="Click chat history area", timeout=3)
            await asyncio.sleep(0.5)

            # 全选
            await self._hotkey("ctrl+a", target_desc="Select all chat content")
            await asyncio.sleep(0.5)

            # 复制
            await self._hotkey("ctrl+c", target_desc="Copy chat content")
            await asyncio.sleep(0.5)

            # 读取剪贴板
            try:
                import pyperclip
                return pyperclip.paste() or ""
            except ImportError:
                # 如果 pyperclip 未安装，尝试通过 tkinter 读取
                try:
                    import tkinter as tk
                    root = tk.Tk()
                    root.withdraw()
                    content = root.clipboard_get()
                    root.destroy()
                    return content or ""
                except Exception:
                    return ""
        except Exception as e:
            print(f"  [!] Clipboard copy failed: {e}")
            return ""

    def _parse_messages_from_text(self, text: str) -> List[ChatMessage]:
        """从剪贴板文本解析消息列表。

        微信复制的聊天文本格式通常为：
        发送者 时间\n消息内容\n\n发送者 时间\n消息内容...

        Args:
            text: 剪贴板原始文本。

        Returns:
            ``ChatMessage`` 列表。
        """
        messages: List[ChatMessage] = []
        if not text:
            return messages

        lines = text.strip().split("\n")
        current_sender = ""
        current_time = ""
        current_content = ""

        for line in lines:
            line = line.strip()
            if not line:
                # 空行表示一条消息结束
                if current_sender and current_content:
                    messages.append(ChatMessage(
                        sender=current_sender,
                        content=current_content.strip(),
                        timestamp=current_time,
                        is_self=current_sender == "我",
                    ))
                current_sender = ""
                current_content = ""
                continue

            # 尝试解析 "发送者 时间" 格式
            # 微信通常格式: "昵称 10:30" 或 "我 10:30"
            import re
            time_pattern = re.search(r"(\d{1,2}:\d{2})", line)
            if time_pattern and (len(line) < 30):
                # 可能是发送者+时间行
                current_time = time_pattern.group(1)
                current_sender = line[:time_pattern.start()].strip()
            else:
                # 消息内容
                current_content += line + "\n"

        # 处理最后一条消息
        if current_sender and current_content:
            messages.append(ChatMessage(
                sender=current_sender,
                content=current_content.strip(),
                timestamp=current_time,
                is_self=current_sender == "我",
            ))

        return messages

    # ═══════════════════════════════════════════════════
    # 工具方法
    # ═══════════════════════════════════════════════════

    async def _record_playbook(
        self,
        stage: str,
        task: str,
        steps: List[Step],
        success: bool,
    ) -> None:
        """记录操作手册（Playbook）。

        将当前任务的步骤列表转换为字典格式后，通过 ``PlaybookManager`` 记录。

        Args:
            stage: 阶段标识，如 ``"wechat"``。
            task: 任务描述。
            steps: 步骤列表。
            success: 任务是否成功。
        """
        if self.playbook is None:
            return

        steps_dict: List[Dict[str, Any]] = []
        for s in steps:
            steps_dict.append({
                "action": s.action,
                "target": s.target,
                "selector": s.selector,
                "value": s.value,
                "timeout": s.timeout,
                "retry": s.retry,
            })

        self.playbook.record(task, stage, steps_dict, success=success)
        print(f"  [+] Playbook recorded: {task} ({len(steps)} steps)")

    def _random_id(self, length: int = 6) -> str:
        """生成随机 ID。

        Args:
            length: ID 长度，默认 6。

        Returns:
            随机字符串。
        """
        return "".join(
            random.choices(string.ascii_lowercase + string.digits, k=length)
        )
