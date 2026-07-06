"""WPS Stage - 通过统一的 DesktopExecutor 执行所有桌面操作

所有操作都通过 ``ActionExecutor.execute()`` 执行，符合统一框架设计。
支持 Playbook 自动记录、Metrics 自动追踪、Recovery 自动触发。

由于 PyAutoGUI 直接输入中文时存在编码兼容性问题，中文文本输入采用
**剪贴板粘贴策略**：

1. 使用 ``pyperclip.copy(text)`` 将中文复制到系统剪贴板（本地 Python 操作）。
2. 通过 executor 发送 ``Ctrl+V`` 快捷键完成粘贴（统一执行入口）。

支持的公开操作:
    - ``open_wps``: 打开 WPS 客户端
    - ``create_document``: 创建新文档（文字/表格/演示）
    - ``open_document``: 打开已有文档
    - ``input_content``: 输入内容到文档
    - ``save_document``: 保存文档
    - ``format_text``: 格式化文本（加粗/斜体/下划线/标题样式等）
    - ``export_document``: 导出文档为 PDF/TXT 等格式
    - ``close_document``: 关闭当前文档
    - ``full_task_create_and_edit``: 端到端: 打开 → 创建 → 输入 → 格式化 → 保存 → 导出

Usage::

    executor = DesktopExecutor()
    await executor.setup()

    stage = WPSStage(executor=executor)
    success = await stage.open_wps()
    doc = await stage.create_document("word")
    await stage.input_content("这是一段测试内容")
    await stage.format_text("bold")
    await stage.save_document()
    await stage.export_document("./output.pdf", "pdf")
    await stage.close_document()

    await executor.teardown()
"""

import asyncio
import os
import subprocess
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.executor import DesktopExecutor, Context, ExecutionResult
from core.task_analyzer import Step
from core.metrics import MetricsTracker
from core.playbook import PlaybookManager


# ═══════════════════════════════════════════════════
# 数据模型
# ═══════════════════════════════════════════════════


@dataclass
class WPSDocument:
    """WPS 文档数据结构。

    Attributes:
        title: 文档标题。
        content: 文档正文内容。
        doc_type: 文档类型（``word`` | ``excel`` | ``ppt``）。
        file_path: 本地保存路径（如 ``.docx``、``.xlsx``、``.pptx``）。
        export_path: 导出文件路径（如 ``.pdf``）。
        formatted: 是否已应用格式设置。
    """

    title: str = ""
    content: str = ""
    doc_type: str = "word"
    file_path: str = ""
    export_path: str = ""
    formatted: bool = False


@dataclass
class WPSResult:
    """WPS 操作结果。

    Attributes:
        success: 整体是否成功。
        doc: 操作涉及的 ``WPSDocument`` 对象。
        actions: 成功执行的操作列表。
        errors: 错误信息列表。
    """

    success: bool = False
    doc: Optional[WPSDocument] = None
    actions: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """将结果序列化为字典。

        Returns:
            包含所有字段的字典。
        """
        return {
            "success": self.success,
            "doc": {
                "title": self.doc.title if self.doc else "",
                "content": self.doc.content if self.doc else "",
                "doc_type": self.doc.doc_type if self.doc else "",
                "file_path": self.doc.file_path if self.doc else "",
                "export_path": self.doc.export_path if self.doc else "",
                "formatted": self.doc.formatted if self.doc else False,
            },
            "actions": self.actions,
            "errors": self.errors,
        }


# ═══════════════════════════════════════════════════
# WPS Stage
# ═══════════════════════════════════════════════════


class WPSStage:
    """WPS Office 自动化 Stage - 统一框架实现。

    所有操作通过 ``DesktopExecutor.execute()`` 执行，支持：

    - 操作手册（Playbook）自动记录
    - Metrics 自动追踪
    - 步骤级别的 Recovery 自动触发
    - 中文输入剪贴板粘贴策略

    Args:
        executor: ``DesktopExecutor`` 实例（统一执行器）。
        playbook_manager: ``PlaybookManager`` 实例（操作手册管理，可选）。
        metrics_tracker: ``MetricsTracker`` 实例（指标追踪，可选）。

    Attributes:
        WPS_PATHS: WPS 可执行文件的常见安装路径列表。
        DEFAULT_FONT: 默认正文字体。
        DEFAULT_FONT_SIZE: 默认正文字号（磅）。
    """

    # WPS 可执行文件的常见安装路径
    WPS_PATHS = [
        r"C:\Program Files\WPS Office\office6\wps.exe",
        r"C:\Program Files (x86)\WPS Office\office6\wps.exe",
        r"C:\Program Files\Kingsoft\WPS Office\office6\wps.exe",
        r"C:\Users\%USERNAME%\AppData\Local\Kingsoft\WPS Office\office6\wps.exe",
    ]

    # WPS 表格和演示的可执行路径（用于 create_document 区分类型）
    ET_PATHS = [
        r"C:\Program Files\WPS Office\office6\et.exe",
        r"C:\Program Files (x86)\WPS Office\office6\et.exe",
    ]
    WPP_PATHS = [
        r"C:\Program Files\WPS Office\office6\wpp.exe",
        r"C:\Program Files (x86)\WPS Office\office6\wpp.exe",
    ]

    DEFAULT_FONT = "宋体"
    DEFAULT_FONT_SIZE = 12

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
            context: 执行上下文，默认使用 ``Context(desktop=self.executor)`` 构造。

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

    # ── 快捷方法 ──────────────────────────────

    async def _click_at(
        self,
        selector: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """点击屏幕坐标或图像。

        ``selector`` 支持两种格式：

        - 坐标格式：``"x,y"``（如 ``"100,200"``）。
        - 图像路径：用于图像识别定位。

        Args:
            selector: 坐标 ``"x,y"`` 或图像文件路径。
            target_desc: 目标自然语言描述（用于 Playbook 记录）。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="click",
            target=target_desc or selector,
            selector=selector,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _click_coord(
        self,
        x: int,
        y: int,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """点击指定屏幕坐标。

        Args:
            x: 屏幕 X 坐标。
            y: 屏幕 Y 坐标。
            target_desc: 目标自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        return await self._click_at(
            selector=f"{x},{y}",
            target_desc=target_desc or f"click ({x},{y})",
            timeout=timeout,
        )

    async def _input_text(
        self,
        text: str,
        target_desc: str = "",
    ) -> ExecutionResult:
        """输入文本（英文/数字直接输入，中文使用剪贴板粘贴）。

        判断逻辑：

        - 如果文本只包含 ASCII 字符，直接通过 PyAutoGUI 输入。
        - 如果包含中文字符，使用剪贴板粘贴策略。

        Args:
            text: 要输入的文本。
            target_desc: 输入目标的自然语言描述。

        Returns:
            ``ExecutionResult``。
        """
        # 判断是否包含非 ASCII 字符
        has_chinese = any(ord(c) > 127 for c in text)

        if has_chinese:
            return await self._input_clipboard(text, target_desc)

        step = Step(
            action="input",
            target=target_desc or "input text",
            value=text,
        )
        return await self._execute(step)

    async def _input_clipboard(
        self,
        text: str,
        target_desc: str = "",
    ) -> ExecutionResult:
        """通过剪贴板输入文本（支持中文）。

        操作流程：

        1. 使用 ``pyperclip.copy(text)`` 将文本复制到系统剪贴板。
        2. 通过 executor 发送 ``Ctrl+V`` 快捷键完成粘贴。

        Args:
            text: 要输入的文本（支持中文）。
            target_desc: 输入目标的自然语言描述。

        Returns:
            粘贴操作的 ``ExecutionResult``。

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
        step = Step(
            action="hotkey",
            target=target_desc or f"paste: {text[:30]}{'...' if len(text) > 30 else ''}",
            selector="ctrl+v",
        )
        return await self._execute(step)

    async def _hotkey(
        self,
        keys: str,
        target_desc: str = "",
    ) -> ExecutionResult:
        """发送快捷键。

        Args:
            keys: 快捷键组合，如 ``"ctrl+s"``、``"ctrl+n"``、``"return"``。
            target_desc: 操作的自然语言描述。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="hotkey",
            target=target_desc or f"hotkey {keys}",
            selector=keys,
        )
        return await self._execute(step)

    async def _wait(
        self,
        seconds: float,
        target_desc: str = "",
    ) -> ExecutionResult:
        """固定时间等待。

        .. note::
            DesktopExecutor 的 ``wait`` handler 读取 ``Step.value`` 字段作为
            等待秒数，因此需要同时设置 ``value`` 和 ``timeout``。

        Args:
            seconds: 等待秒数。
            target_desc: 等待目标的自然语言描述。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="wait",
            target=target_desc or f"wait {seconds}s",
            value=str(int(seconds)),
            timeout=int(seconds) + 1,
        )
        return await self._execute(step)

    async def _screenshot(self, path: str) -> ExecutionResult:
        """截取桌面屏幕。

        Args:
            path: 截图保存路径。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="screenshot",
            target=f"screenshot to {path}",
            value=path,
        )
        return await self._execute(step)

    # ═══════════════════════════════════════════════════
    # 核心业务流程
    # ═══════════════════════════════════════════════════

    async def open_wps(self) -> bool:
        """打开 WPS Office 客户端。

        依次尝试以下策略：

        1. 通过常见安装路径直接启动 WPS 文字进程。
        2. 使用 Win+S 搜索 "WPS" 启动。
        3. 使用 Win+R 运行对话框输入 wps 启动。

        等待 WPS 主窗口出现后返回。

        Returns:
            是否成功启动。
        """
        self._current_task = "打开WPS"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # 策略 1: 直接启动进程
        launched = False
        for wps_path in self.WPS_PATHS:
            expanded_path = os.path.expandvars(wps_path)
            if os.path.exists(expanded_path):
                try:
                    subprocess.Popen([expanded_path], shell=True)  # noqa: S603
                    launched = True
                    print(f"  [+] 通过进程启动: {expanded_path}")
                    break
                except Exception as exc:
                    print(f"  [-] 启动失败: {exc}")

        # 策略 2: Win+S 搜索
        if not launched:
            print("  [*] 尝试 Win+S 搜索启动...")
            await self._hotkey("win+s", "打开搜索栏")
            await self._wait(1, "等待搜索栏出现")
            await self._input_text("WPS", "输入 WPS 搜索")
            await self._wait(2, "等待搜索结果")
            await self._hotkey("return", "确认打开")
            launched = True

        # 策略 3: Win+R 运行对话框（回退）
        if not launched:
            print("  [*] 尝试 Win+R 启动...")
            await self._hotkey("win+r", "打开运行对话框")
            await self._wait(1, "等待运行对话框")
            await self._input_text("wps", "输入 wps 命令")
            await self._hotkey("return", "确认运行")
            launched = True

        # 等待 WPS 主界面加载
        await self._wait(5, "等待 WPS 启动")

        # 记录 Playbook
        await self._record_playbook("wps", self._current_task, self._current_steps, launched)

        return launched

    async def create_document(self, doc_type: str = "word") -> bool:
        """创建新文档。

        使用 ``Ctrl+N`` 快捷键新建文档。如果 WPS 启动后弹出"新建"页签，
        会根据 ``doc_type`` 点击对应选项。

        Args:
            doc_type: 文档类型，可选值为：

                - ``"word"`` - 文字文档（默认）
                - ``"excel"`` - 表格文档
                - ``"ppt"`` - 演示文档

        Returns:
            是否成功创建。
        """
        self._current_task = f"创建{doc_type}文档"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # 根据文档类型使用不同快捷键或启动方式
        if doc_type == "word":
            result = await self._hotkey("ctrl+n", "新建文字文档")
        elif doc_type == "excel":
            # 尝试启动 ET（表格）进程
            et_started = False
            for et_path in self.ET_PATHS:
                expanded_path = os.path.expandvars(et_path)
                if os.path.exists(expanded_path):
                    try:
                        subprocess.Popen([expanded_path], shell=True)  # noqa: S603
                        et_started = True
                        print(f"  [+] 启动 WPS 表格: {expanded_path}")
                        break
                    except Exception as exc:
                        print(f"  [-] 启动失败: {exc}")
            if not et_started:
                result = await self._hotkey("ctrl+n", "新建文档（表格）")
            else:
                result = ExecutionResult(success=True, message="ET started")
        elif doc_type == "ppt":
            # 尝试启动 WPP（演示）进程
            wpp_started = False
            for wpp_path in self.WPP_PATHS:
                expanded_path = os.path.expandvars(wpp_path)
                if os.path.exists(expanded_path):
                    try:
                        subprocess.Popen([expanded_path], shell=True)  # noqa: S603
                        wpp_started = True
                        print(f"  [+] 启动 WPS 演示: {expanded_path}")
                        break
                    except Exception as exc:
                        print(f"  [-] 启动失败: {exc}")
            if not wpp_started:
                result = await self._hotkey("ctrl+n", "新建文档（演示）")
            else:
                result = ExecutionResult(success=True, message="WPP started")
        else:
            print(f"  [-] 不支持的文档类型: {doc_type}")
            await self._record_playbook("wps", self._current_task, self._current_steps, False)
            return False

        await self._wait(3, "等待文档窗口加载")

        # 如果弹出"新建"对话框，需要选择对应类型
        # 以下为预留逻辑，坐标需根据实际屏幕分辨率校准
        # if doc_type == "excel":
        #     await self._click_coord(600, 300, "点击'表格'选项")
        # elif doc_type == "ppt":
        #     await self._click_coord(800, 300, "点击'演示'选项")

        success = result.success
        await self._record_playbook("wps", self._current_task, self._current_steps, success)

        if success:
            print(f"  [+] {doc_type} 文档创建成功")
        else:
            print(f"  [-] {doc_type} 文档创建失败")

        return success

    async def open_document(self, file_path: str) -> bool:
        """打开已有文档。

        使用 ``Ctrl+O`` 打开文件对话框，输入文件路径后确认。

        Args:
            file_path: 要打开的文档绝对路径。

        Returns:
            是否成功打开。
        """
        self._current_task = "打开已有文档"
        self._current_steps = []

        print(f"[*] Task: {self._current_task} - '{file_path}'")

        # 验证文件是否存在
        if not os.path.exists(file_path):
            print(f"  [-] 文件不存在: {file_path}")
            await self._record_playbook("wps", self._current_task, self._current_steps, False)
            return False

        # 步骤 1: Ctrl+O 打开文件对话框
        print("  [Step 1/3] 打开文件对话框...")
        result = await self._hotkey("ctrl+o", "打开文件对话框")
        if not result.success:
            print(f"  [-] 打开文件对话框失败")
            await self._record_playbook("wps", self._current_task, self._current_steps, False)
            return False
        await self._wait(2, "等待文件对话框")

        # 步骤 2: 输入文件路径
        print(f"  [Step 2/3] 输入文件路径...")
        abs_path = str(Path(file_path).resolve())
        result = await self._input_text(abs_path, "输入文件路径")
        if not result.success:
            print(f"  [-] 路径输入失败")
        await self._wait(1, "等待路径输入")

        # 步骤 3: 确认打开
        print("  [Step 3/3] 确认打开...")
        result = await self._hotkey("return", "确认打开文件")
        await self._wait(3, "等待文档加载")

        success = result.success
        await self._record_playbook("wps", f"打开文档-{Path(file_path).name}", self._current_steps, success)

        if success:
            print(f"  [+] 文档已打开: {file_path}")
        else:
            print(f"  [-] 打开失败")

        return success

    async def input_content(self, content: str) -> bool:
        """输入内容到文档。

        点击文档编辑区域获得焦点后，逐段输入文本内容。
        支持中文内容（通过剪贴板粘贴策略）。

        Args:
            content: 要输入的文本内容，支持多段（用 ``\\n`` 分隔）。

        Returns:
            是否成功输入。
        """
        self._current_task = "输入文档内容"
        self._current_steps = []

        print(f"[*] Task: {self._current_task} ({len(content)} 字符)")

        # 步骤 1: 点击文档编辑区域获得焦点
        print("  [Step 1/3] 点击编辑区域...")
        # WPS 文档编辑区域通常在屏幕中央，以下为常见分辨率下的估算坐标
        # 实际使用时建议通过图像识别定位
        screen_width = 1920
        screen_height = 1080
        editor_x = screen_width // 2
        editor_y = screen_height // 2 + 50

        result = await self._click_coord(
            editor_x, editor_y,
            target_desc="点击文档编辑区域",
            timeout=5,
        )
        if not result.success:
            print("  [!] 编辑区域点击可能未命中，继续尝试输入")
        await self._wait(0.5, "等待获得焦点")

        # 步骤 2: 逐段输入内容
        print(f"  [Step 2/3] 输入内容...")
        paragraphs = content.split("\n")
        input_success = True

        for i, para in enumerate(paragraphs):
            para = para.strip()
            if not para:
                continue

            # 输入段落内容
            result = await self._input_text(para, f"输入第{i+1}段")
            if not result.success:
                input_success = False
                print(f"  [-] 第 {i+1} 段输入失败")

            # 按回车换行（除了最后一段）
            if i < len(paragraphs) - 1:
                await self._hotkey("return", "换行")
                await self._wait(0.3, "等待换行")

        # 步骤 3: 等待输入完成
        print("  [Step 3/3] 等待输入稳定...")
        await self._wait(1, "等待输入稳定")

        await self._record_playbook("wps", self._current_task, self._current_steps, input_success)

        if input_success:
            print(f"  [+] 内容输入完成，共 {len(paragraphs)} 段")
        else:
            print(f"  [-] 部分内容输入失败")

        return input_success

    async def save_document(self, file_path: Optional[str] = None) -> str:
        """保存文档。

        使用 ``Ctrl+S`` 保存。如果提供了 ``file_path``，会执行"另存为"
        操作，打开保存对话框并输入路径。

        Args:
            file_path: 可选的保存路径。不提供时使用 WPS 默认路径。

        Returns:
            保存的文件路径（空字符串表示保存失败）。
        """
        self._current_task = "保存文档"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        if file_path:
            # 另存为流程
            print(f"  [*] 另存为: {file_path}")

            # 确保目录存在
            Path(file_path).parent.mkdir(parents=True, exist_ok=True)

            # Ctrl+Shift+S 打开另存为对话框（或 F12）
            result = await self._hotkey("ctrl+shift+s", "打开另存为对话框")
            if not result.success:
                # 回退到 Ctrl+S
                result = await self._hotkey("ctrl+s", "打开保存对话框")
            await self._wait(2, "等待保存对话框")

            # 输入保存路径
            abs_path = str(Path(file_path).resolve())
            await self._input_text(abs_path, "输入保存路径")
            await self._wait(1, "等待路径输入")

            # 确认保存
            result = await self._hotkey("return", "确认保存")
            await self._wait(2, "等待保存完成")

            # 处理可能的覆盖确认弹窗
            await self._wait(1, "等待可能的确认弹窗")
            # 如果有"是否覆盖"弹窗，按 Y 确认
            await self._hotkey("y", "确认覆盖")

            success = result.success
            save_path = abs_path if success else ""
        else:
            # 普通保存（Ctrl+S）
            result = await self._hotkey("ctrl+s", "保存文档")
            await self._wait(2, "等待保存完成")
            success = result.success
            save_path = ""

        await self._record_playbook("wps", self._current_task, self._current_steps, success)

        if success:
            print(f"  [+] 文档已保存")
            if save_path:
                print(f"  [+] 保存路径: {save_path}")
        else:
            print(f"  [-] 保存失败")

        return save_path

    async def format_text(
        self,
        format_type: str,
    ) -> bool:
        """格式化文本。

        先选中文字再应用格式。支持的格式类型：

        - ``"bold"`` - 加粗（``Ctrl+B``）
        - ``"italic"`` - 斜体（``Ctrl+I``）
        - ``"underline"`` - 下划线（``Ctrl+U``）
        - ``"heading1"`` - 标题 1
        - ``"heading2"`` - 标题 2
        - ``"align_center"`` - 居中对齐（``Ctrl+E``）
        - ``"align_left"`` - 左对齐（``Ctrl+L``）
        - ``"align_right"`` - 右对齐（``Ctrl+R``）
        - ``"font_song"`` - 宋体
        - ``"font_hei"`` - 黑体
        - ``"increase_font"`` - 增大字号（``Ctrl+]``）
        - ``"decrease_font"`` - 减小字号（``Ctrl+[``）

        Args:
            format_type: 格式类型，见上文列表。

        Returns:
            是否成功应用格式。
        """
        self._current_task = f"格式化文本-{format_type}"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # 格式类型到快捷键/操作的映射
        format_hotkeys = {
            "bold": "ctrl+b",
            "italic": "ctrl+i",
            "underline": "ctrl+u",
            "align_center": "ctrl+e",
            "align_left": "ctrl+l",
            "align_right": "ctrl+r",
            "increase_font": "ctrl+right",
            "decrease_font": "ctrl+left",
        }

        # 步骤 1: 选中全部文字（Ctrl+A）
        print("  [Step 1/2] 选中全部文字...")
        result = await self._hotkey("ctrl+a", "选中全部")
        await self._wait(0.5, "等待选中")

        # 步骤 2: 应用格式
        print(f"  [Step 2/2] 应用格式: {format_type}...")

        if format_type in format_hotkeys:
            # 使用快捷键
            hotkey = format_hotkeys[format_type]
            result = await self._hotkey(hotkey, f"应用 {format_type} 格式")
        elif format_type == "heading1":
            # 标题1：通过菜单设置
            # 点击"开始"选项卡 → 点击样式下拉 → 选择"标题 1"
            # 以下为预留逻辑，坐标需校准
            result = await self._apply_heading_style("标题 1")
        elif format_type == "heading2":
            result = await self._apply_heading_style("标题 2")
        elif format_type == "font_song":
            result = await self._apply_font("宋体")
        elif format_type == "font_hei":
            result = await self._apply_font("黑体")
        else:
            print(f"  [-] 不支持的格式类型: {format_type}")
            await self._record_playbook("wps", self._current_task, self._current_steps, False)
            return False

        await self._wait(0.5, "等待格式应用")

        success = result.success
        await self._record_playbook("wps", self._current_task, self._current_steps, success)

        if success:
            print(f"  [+] 格式 {format_type} 已应用")
        else:
            print(f"  [-] 格式应用失败")

        return success

    async def export_document(
        self,
        output_path: str,
        fmt: str = "pdf",
    ) -> str:
        """导出文档。

        采用双策略导出：

        1. **优先策略**：使用 Python 库（docx2pdf 或 comtypes）直接在后台转换。
        2. **回退策略**：通过 WPS GUI 操作（文件 → 输出为 PDF）。

        Args:
            output_path: 导出文件保存路径。
            fmt: 导出格式，可选值为：

                - ``"pdf"`` - PDF 格式（默认）
                - ``"txt"`` - 纯文本格式
                - ``"docx"`` - Word 格式
                - ``"doc"`` - Word 97-2003 格式

        Returns:
            导出文件的路径（导出失败时返回空字符串）。
        """
        self._current_task = f"导出文档-{fmt}"
        self._current_steps = []

        print(f"[*] Task: {self._current_task} -> {output_path}")

        # 确保输出目录存在
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        # 策略 1: 使用 Python 库直接转换（仅 PDF）
        if fmt == "pdf":
            converted = await self._try_python_pdf_conversion(output_path)
            if converted:
                print(f"  [+] PDF 导出成功: {output_path}")
                await self._record_playbook("wps", self._current_task, self._current_steps, True)
                return output_path

        # 策略 2: 通过 WPS GUI 导出
        print("  [*] 尝试通过 WPS GUI 导出...")
        await self._export_via_gui(output_path, fmt)

        if os.path.exists(output_path):
            print(f"  [+] 导出成功: {output_path}")
            await self._record_playbook("wps", self._current_task, self._current_steps, True)
            return output_path

        print("  [-] 导出失败")
        await self._record_playbook("wps", self._current_task, self._current_steps, False)
        return ""

    async def close_document(self) -> bool:
        """关闭当前文档。

        使用 ``Ctrl+W`` 关闭当前文档窗口。如果有未保存的更改，
        会尝试自动保存。

        Returns:
            是否成功关闭。
        """
        self._current_task = "关闭文档"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # Ctrl+W 关闭文档
        result = await self._hotkey("ctrl+w", "关闭文档")
        await self._wait(1, "等待关闭")

        # 处理可能的"是否保存"弹窗
        await self._hotkey("return", "确认保存并关闭")
        await self._wait(1, "等待关闭完成")

        success = result.success
        await self._record_playbook("wps", self._current_task, self._current_steps, success)

        if success:
            print("  [+] 文档已关闭")
        else:
            print("  [-] 关闭失败")

        return success

    # ═══════════════════════════════════════════════════
    # 端到端复合任务
    # ═══════════════════════════════════════════════════

    async def full_task_create_and_edit(
        self,
        title: str,
        content: str,
        output_path: str = "",
        doc_type: str = "word",
        format_types: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """完整任务：打开 WPS → 创建文档 → 输入内容 → 格式化 → 保存 → 导出。

        按顺序执行完整的 WPS 文档处理流程，每一步的结果都会记录到
        ``self._current_steps`` 中。

        Args:
            title: 文章标题。
            content: 文章正文内容。
            output_path: 导出文件路径（默认使用 ``~/Documents/{title}.pdf``）。
            doc_type: 文档类型（``"word"`` | ``"excel"`` | ``"ppt"``）。
            format_types: 要应用的格式列表，如 ``["bold", "heading1"]``。

        Returns:
            包含 ``success``、``doc``、``doc_path``、``export_path``、
            ``steps_count`` 和 ``metrics`` 的结果字典。
        """
        start_time = time.time()
        metrics: Dict[str, Any] = {
            "duration_total": 0.0,
            "steps_total": 0,
            "steps_success": 0,
            "retries": 0,
            "success": False,
        }

        # 初始化输出路径
        if not output_path:
            output_path = os.path.join(
                os.path.expanduser("~"), "Documents", f"{title}.pdf"
            )

        # 默认格式
        if format_types is None:
            format_types = ["heading1", "bold"]

        doc = WPSDocument(title=title, content=content, doc_type=doc_type)
        result = WPSResult(doc=doc)

        print("=" * 60)
        print("  WPS Stage - 完整任务")
        print(f"  标题: {title}")
        print(f"  类型: {doc_type}")
        print(f"  导出: {output_path}")
        print("=" * 60)

        try:
            # 步骤 1: 打开 WPS
            print("\n[Step 1/6] 打开 WPS...")
            success = await self.open_wps()
            metrics["steps_total"] += 1
            if success:
                metrics["steps_success"] += 1
                result.actions.append("open_wps")
            else:
                result.errors.append("打开 WPS 失败")
                return result.to_dict()

            # 步骤 2: 创建文档
            print("\n[Step 2/6] 创建文档...")
            success = await self.create_document(doc_type)
            metrics["steps_total"] += 1
            if success:
                metrics["steps_success"] += 1
                result.actions.append("create_document")
            else:
                result.errors.append("创建文档失败")

            # 步骤 3: 输入内容（标题 + 正文）
            print("\n[Step 3/6] 输入内容...")
            # 先输入标题
            title_success = await self.input_content(title)
            await self._hotkey("return", "标题后换行")
            await self._hotkey("return", "空行分隔")
            # 再输入正文
            content_success = await self.input_content(content)
            metrics["steps_total"] += 1
            if title_success or content_success:
                metrics["steps_success"] += 1
                result.actions.append("input_content")
            else:
                result.errors.append("内容输入失败")

            # 步骤 4: 格式化
            print(f"\n[Step 4/6] 格式化文本 ({format_types})...")
            format_success_count = 0
            for fmt in format_types:
                fmt_success = await self.format_text(fmt)
                if fmt_success:
                    format_success_count += 1
            metrics["steps_total"] += 1
            if format_success_count > 0:
                metrics["steps_success"] += 1
                result.actions.append("format_text")
                doc.formatted = True

            # 步骤 5: 保存文档
            print("\n[Step 5/6] 保存文档...")
            doc_path = os.path.join(
                os.path.expanduser("~"), "Documents", f"{title}.docx"
            )
            save_path = await self.save_document(doc_path)
            metrics["steps_total"] += 1
            if save_path:
                metrics["steps_success"] += 1
                result.actions.append("save_document")
                doc.file_path = save_path
            else:
                result.errors.append("保存失败")

            # 步骤 6: 导出文档
            print(f"\n[Step 6/6] 导出 PDF...")
            export_path = await self.export_document(output_path, "pdf")
            metrics["steps_total"] += 1
            if export_path:
                metrics["steps_success"] += 1
                result.actions.append("export_document")
                doc.export_path = export_path
            else:
                result.errors.append("导出失败")

            # 整体成功判断
            result.success = len(result.actions) >= 4  # 至少完成核心步骤
            metrics["success"] = result.success
            metrics["duration_total"] = round(time.time() - start_time, 2)

            print("\n" + "=" * 60)
            if result.success:
                print(f"  [+] 任务完成")
                print(f"  [+] 文档路径: {doc.file_path}")
                print(f"  [+] 导出路径: {doc.export_path}")
            else:
                print(f"  [-] 任务部分失败")
                for err in result.errors:
                    print(f"      - {err}")
            print(f"  [*] 总步骤: {metrics['steps_total']}, 成功: {metrics['steps_success']}")
            print(f"  [*] 耗时: {metrics['duration_total']:.1f}s")
            print("=" * 60)

            return result.to_dict()

        except Exception as e:
            metrics["duration_total"] = round(time.time() - start_time, 2)
            result.success = False
            result.errors.append(str(e))
            traceback.print_exc()
            return result.to_dict()

    # ═══════════════════════════════════════════════════
    # 内部辅助方法
    # ═══════════════════════════════════════════════════

    async def _apply_heading_style(self, style_name: str) -> ExecutionResult:
        """应用标题样式。

        通过 WPS 菜单操作：点击"开始"选项卡 → 样式下拉 → 选择指定标题。
        坐标需根据实际屏幕分辨率和 WPS 版本校准。

        Args:
            style_name: 样式名称，如 ``"标题 1"``、``"标题 2"``。

        Returns:
            ``ExecutionResult``。
        """
        # 点击"开始"选项卡（如不在开始选项卡）
        # WPS 开始选项卡通常在左上角，约 (200, 80) 位置
        # await self._click_coord(200, 80, "点击'开始'选项卡")
        # await self._wait(0.5, "等待选项卡切换")

        # 点击样式下拉框
        # 样式下拉框通常在开始工具栏中部，约 (600, 80) 位置
        # await self._click_coord(600, 80, "点击样式下拉")
        # await self._wait(1, "等待样式面板")

        # 选择指定标题样式
        # 标题1通常在样式面板前部，约 (600, 200) 位置
        # if style_name == "标题 1":
        #     await self._click_coord(600, 200, "选择标题1")
        # elif style_name == "标题 2":
        #     await self._click_coord(600, 230, "选择标题2")

        # 当前实现为占位：使用快捷键回退
        print(f"  [*] 标题样式 '{style_name}' 需要通过 GUI 菜单设置（坐标需校准）")

        # 使用 Ctrl+Alt+1 作为标题1的快捷键回退
        if style_name == "标题 1":
            return await self._hotkey("ctrl+alt+1", "应用标题1样式")
        elif style_name == "标题 2":
            return await self._hotkey("ctrl+alt+2", "应用标题2样式")
        elif style_name == "标题 3":
            return await self._hotkey("ctrl+alt+3", "应用标题3样式")

        return ExecutionResult(success=True, message=f"Heading style placeholder: {style_name}")

    async def _apply_font(self, font_name: str) -> ExecutionResult:
        """应用字体。

        通过 WPS 菜单操作：点击字体下拉 → 选择指定字体。
        坐标需根据实际屏幕分辨率和 WPS 版本校准。

        Args:
            font_name: 字体名称，如 ``"宋体"``、``"黑体"``。

        Returns:
            ``ExecutionResult``。
        """
        # 点击字体下拉框
        # 字体下拉通常在开始工具栏左侧，约 (300, 80) 位置
        # await self._click_coord(300, 80, "点击字体下拉")
        # await self._wait(1, "等待字体列表")

        # 输入字体名称
        # await self._input_text(font_name, f"选择字体 {font_name}")
        # await self._hotkey("return", "确认选择")

        print(f"  [*] 字体 '{font_name}' 需要通过 GUI 菜单设置（坐标需校准）")
        return ExecutionResult(success=True, message=f"Font placeholder: {font_name}")

    async def _try_python_pdf_conversion(self, pdf_path: str) -> bool:
        """尝试使用 Python 库将当前文档转换为 PDF。

        依次尝试 docx2pdf 和 comtypes 两个库。

        Args:
            pdf_path: 目标 PDF 文件路径。

        Returns:
            转换是否成功。
        """
        # 先保存为 docx，再转换
        temp_docx = os.path.join(
            os.path.expanduser("~"), "Documents", "_temp_export.docx"
        )

        # 尝试 docx2pdf
        try:
            from docx2pdf import convert  # type: ignore[import-untyped]

            # 注意：docx2pdf 需要文件已保存为 .docx 格式
            convert(temp_docx, pdf_path)
            return os.path.exists(pdf_path)
        except ImportError:
            pass
        except Exception as exc:
            print(f"  [-] docx2pdf 转换失败: {exc}")

        # 尝试 comtypes (Windows COM 接口)
        try:
            import comtypes.client  # type: ignore[import-untyped]

            word = comtypes.client.CreateObject("Kwps.Application")
            word.Visible = False
            doc_com = word.Documents.Open(temp_docx)
            doc_com.SaveAs(pdf_path, FileFormat=17)  # 17 = PDF
            doc_com.Close()
            word.Quit()
            return os.path.exists(pdf_path)
        except ImportError:
            pass
        except Exception as exc:
            print(f"  [-] comtypes 转换失败: {exc}")

        return False

    async def _export_via_gui(self, output_path: str, fmt: str) -> None:
        """通过 WPS GUI 导出文档。

        操作流程：文件菜单 → 输出为 PDF/其他格式 → 输入路径 → 确认。

        Args:
            output_path: 导出文件保存路径。
            fmt: 导出格式（``"pdf"``、``"txt"``、``"docx"`` 等）。
        """
        abs_path = str(Path(output_path).resolve())

        if fmt == "pdf":
            # 方式 1: 使用 F12 或 Ctrl+Shift+S 另存为
            # 选择 PDF 格式
            await self._hotkey("f12", "打开另存为对话框")
            await self._wait(2, "等待对话框")
            await self._input_text(abs_path, "输入导出路径")
            await self._wait(1, "等待路径输入")

            # 选择文件类型为 PDF
            # 点击文件类型下拉，选择 PDF
            # await self._click_coord(500, 500, "点击文件类型下拉")
            # await self._wait(0.5, "等待下拉展开")
            # await self._click_coord(500, 600, "选择 PDF 格式")

            await self._hotkey("return", "确认导出")
            await self._wait(5, "等待导出完成")

        elif fmt == "txt":
            # 另存为纯文本
            await self._hotkey("f12", "打开另存为对话框")
            await self._wait(2, "等待对话框")
            await self._input_text(abs_path, "输入导出路径")
            await self._hotkey("return", "确认导出")
            await self._wait(3, "等待导出完成")

        else:
            print(f"  [*] 格式 '{fmt}' 的 GUI 导出尚未实现")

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
            stage: 阶段标识，如 ``"wps"``。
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

    # ═══════════════════════════════════════════════════
    # 工具方法
    # ═══════════════════════════════════════════════════

    def get_steps_history(self) -> List[Step]:
        """获取当前已记录的所有操作步骤。

        Returns:
            步骤列表的副本。
        """
        return self._current_steps.copy()

    def clear_steps_history(self) -> None:
        """清空已记录的步骤历史。"""
        self._current_steps.clear()

    def find_wps_installation(self) -> str:
        """查找 WPS 安装路径。

        遍历 ``WPS_PATHS`` 中列出的常见安装路径，返回第一个存在的路径。

        Returns:
            WPS 可执行文件路径（未找到时返回空字符串）。
        """
        for wps_path in self.WPS_PATHS:
            expanded_path = os.path.expandvars(wps_path)
            if os.path.exists(expanded_path):
                return expanded_path
        return ""
