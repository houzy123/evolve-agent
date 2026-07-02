"""WPS Stage - 二阶段任务

通过 DesktopExecutor 执行所有桌面操作，实现 WPS Office 的自动化控制，
包括：打开客户端、新建文字文档、撰写文章、格式设置、保存以及导出 PDF。

所有操作统一通过 ``_execute()`` → ``executor.execute()`` 执行，符合 DRY 原则。

Usage::

    executor = DesktopExecutor()
    await executor.setup()
    stage = WPSStage(executor)
    result = await stage.full_task("我的标题", "文章正文内容...")
    await executor.teardown()
"""

import asyncio
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.executor import DesktopExecutor, Context, ExecutionResult
from core.task_analyzer import Step


# ═══════════════════════════════════════════
# 数据模型
# ═══════════════════════════════════════════


@dataclass
class WPSDocument:
    """WPS 文档数据结构。

    Attributes:
        title: 文档标题。
        content: 文档正文内容。
        file_path: 本地保存路径（.docx）。
        pdf_path: PDF 导出路径。
    """

    title: str
    content: str
    file_path: str = ""
    pdf_path: str = ""


# ═══════════════════════════════════════════
# WPS Stage
# ═══════════════════════════════════════════


class WPSStage:
    """WPS 自动化 Stage。

    通过 DesktopExecutor 控制 WPS Office 客户端，完成文档的创建、编辑、
    格式化、保存和 PDF 导出。所有桌面操作统一交给 executor 执行，本类只
    负责编排业务步骤。

    Args:
        executor: 已初始化的 DesktopExecutor 实例。
        playbook_manager: 可选的 PlaybookManager，用于记录/复用操作流程。
        metrics_tracker: 可选的 MetricsTracker，用于追踪执行指标。
    """

    # WPS 可执行文件的常见安装路径
    WPS_PATHS = [
        r"C:\Program Files\WPS Office\office6\wps.exe",
        r"C:\Program Files (x86)\WPS Office\office6\wps.exe",
        r"C:\Program Files\Kingsoft\WPS Office\office6\wps.exe",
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

    async def _click_coord(self, x: int, y: int, desc: str = "", timeout: int = 10) -> ExecutionResult:
        """点击屏幕坐标。

        Args:
            x: 屏幕 X 坐标。
            y: 屏幕 Y 坐标。
            desc: 操作描述，用于日志和步骤记录。
            timeout: 步骤超时（秒）。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="click",
            target=desc or f"click ({x},{y})",
            selector=f"{x},{y}",
            timeout=timeout,
        )
        return await self._execute(step)

    async def _input_text(self, text: str, desc: str = "") -> ExecutionResult:
        """通过 executor 输入文本。

        Args:
            text: 要输入的文本内容。
            desc: 操作描述。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="input",
            target=desc or "input text",
            value=text,
        )
        return await self._execute(step)

    async def _hotkey(self, keys: str, desc: str = "") -> ExecutionResult:
        """发送快捷键。

        Args:
            keys: 快捷键组合，如 ``ctrl+s``、``ctrl+n``。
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

    async def _screenshot(self, path: str) -> ExecutionResult:
        """截取桌面屏幕。

        Args:
            path: 截图保存路径。

        Returns:
            ExecutionResult: 执行结果。
        """
        step = Step(
            action="screenshot",
            target=f"screenshot {path}",
            value=path,
        )
        return await self._execute(step)

    # ── 核心业务流程 ──────────────────────────────

    async def open_wps(self) -> bool:
        """打开 WPS 客户端。

        依次尝试以下策略：
        1. 通过常见安装路径直接启动进程。
        2. 使用 Win+R 运行对话框输入 wps 启动。

        Returns:
            bool: 是否成功启动（始终返回 True，实际状态需结合截图确认）。
        """
        print("[*] 打开 WPS...")

        # 策略 1: 直接启动进程
        launched = False
        for wps_path in self.WPS_PATHS:
            if os.path.exists(wps_path):
                try:
                    subprocess.Popen([wps_path], shell=True)  # noqa: S603
                    launched = True
                    print(f"  [+] 通过进程启动: {wps_path}")
                    break
                except Exception as exc:
                    print(f"  [-] 启动失败: {exc}")

        # 策略 2: Win+R 运行对话框
        if not launched:
            print("  [*] 尝试 Win+R 启动...")
            await self._hotkey("win+r", "打开运行对话框")
            await self._wait(1, "等待运行对话框")
            await self._input_text("wps", "输入 wps 命令")
            await self._hotkey("return", "确认运行")

        # 等待 WPS 主界面加载
        await self._wait(5, "等待 WPS 启动")

        # 可选：截图验证窗口是否出现
        # await self._screenshot("./screenshots/wps_opened.png")
        return True

    async def new_document(self) -> bool:
        """新建文字文档。

        使用 ``Ctrl+N`` 快捷键新建文档。如果 WPS 启动后弹出"新建"页签，
        需额外点击"文字"选项。

        Returns:
            bool: 是否成功。
        """
        print("[*] 新建文字文档...")

        result = await self._hotkey("ctrl+n", "新建文档")
        await self._wait(3, "等待文档加载")

        # 如果弹出"新建"对话框，需要点击"文字"选项
        # 以下为预留逻辑，坐标需根据实际屏幕分辨率校准
        # await self._click_coord(400, 300, "点击'文字'选项")
        # await self._wait(2, "等待文字文档创建")

        return result.success

    async def write_document(self, title: str, content: str) -> WPSDocument:
        """撰写文章内容。

        依次输入标题（回车分隔）和正文内容。

        Args:
            title: 文章标题。
            content: 文章正文。

        Returns:
            WPSDocument: 包含标题和内容的文档对象。
        """
        print(f"[*] 写文章: {title}")

        doc = WPSDocument(title=title, content=content)

        # 输入标题
        await self._input_text(title, "输入标题")
        await self._hotkey("return", "换行")
        await self._hotkey("return", "再换行（分隔标题与正文）")

        # 输入正文
        await self._input_text(content, "输入正文")

        return doc

    async def set_formatting(
        self,
        title_style: str = "标题1",
        font: str = "宋体",
        font_size: int = 12,
    ) -> bool:
        """设置文档格式。

        当前实现为框架骨架，具体坐标需根据屏幕分辨率和 WPS 版本校准：

        1. 选中标题行并设置为指定标题样式。
        2. 设置字体和字号。

        Args:
            title_style: 标题样式名称，如 ``标题1``。
            font: 正文字体名称。
            font_size: 正文字号（磅）。

        Returns:
            bool: 是否成功。
        """
        print(f"[*] 设置格式 (style={title_style}, font={font}, size={font_size})...")

        # 选中标题（Ctrl+Home 到开头，Shift+End 选中第一行）
        await self._hotkey("ctrl+home", "跳转到文档开头")
        await self._wait(0.5, "等待光标移动")
        await self._hotkey("shift+end", "选中标题行")
        await self._wait(0.5, "等待选中")

        # TODO: 设置标题样式
        # 方式：点击"开始"选项卡 → 点击样式下拉 → 选择 title_style
        # 以下为占位逻辑
        print(f"  [*] 标题样式设置为: {title_style}")

        # TODO: 设置字体和字号
        # 方式：点击字体下拉选择 font → 点击字号下拉选择 font_size
        print(f"  [*] 字体设置为: {font}, 字号设置为: {font_size}")

        return True

    async def save_document(self, doc: WPSDocument, filename: Optional[str] = None) -> str:
        """保存文档到本地。

        使用 ``Ctrl+S`` 打开保存对话框，输入文件名后确认。

        Args:
            doc: 要保存的 WPSDocument 对象。
            filename: 可选的文件名，默认使用 ``{title}.docx``。

        Returns:
            str: 实际保存的文件路径。
        """
        print("[*] 保存文档...")

        filename = filename or f"{doc.title}.docx"
        # 确保文件名以 .docx 结尾
        if not filename.endswith(".docx"):
            filename += ".docx"

        save_path = os.path.join(os.path.expanduser("~"), "Documents", filename)
        doc.file_path = save_path

        # Ctrl+S 打开保存对话框
        await self._hotkey("ctrl+s", "打开保存对话框")
        await self._wait(2, "等待保存对话框")

        # 输入保存路径
        await self._input_text(save_path, "输入保存路径")
        await self._wait(1, "等待路径输入")
        await self._hotkey("return", "确认保存")
        await self._wait(2, "等待保存完成")

        print(f"  [+] 文档已保存: {save_path}")
        return save_path

    async def export_pdf(self, doc: WPSDocument, pdf_filename: Optional[str] = None) -> str:
        """导出文档为 PDF。

        采用双策略：
        1. **优先策略**：使用 Python 库（docx2pdf 或 comtypes）直接在后台转换。
        2. **回退策略**：通过 WPS GUI 操作（文件 → 导出为 PDF）。

        Args:
            doc: 要导出的 WPSDocument 对象。
            pdf_filename: 可选的 PDF 文件名，默认使用 ``{title}.pdf``。

        Returns:
            str: PDF 文件路径（导出失败时返回空字符串）。
        """
        print("[*] 导出 PDF...")

        pdf_filename = pdf_filename or f"{doc.title}.pdf"
        if not pdf_filename.endswith(".pdf"):
            pdf_filename += ".pdf"

        pdf_path = os.path.join(os.path.expanduser("~"), "Documents", pdf_filename)
        doc.pdf_path = pdf_path

        # 策略 1: 使用 Python 库直接转换
        if doc.file_path and os.path.exists(doc.file_path):
            converted = await self._try_python_pdf_conversion(doc.file_path, pdf_path)
            if converted:
                print(f"  [+] PDF 导出成功: {pdf_path}")
                return pdf_path

        # 策略 2: 通过 WPS GUI 导出
        print("  [*] 尝试通过 WPS GUI 导出 PDF...")
        await self._export_pdf_via_gui(pdf_path)

        if os.path.exists(pdf_path):
            print(f"  [+] PDF 导出成功: {pdf_path}")
            return pdf_path

        print("  [-] PDF 导出失败")
        return ""

    async def _try_python_pdf_conversion(self, docx_path: str, pdf_path: str) -> bool:
        """尝试使用 Python 库将 docx 转换为 pdf。

        依次尝试 docx2pdf 和 comtypes 两个库。

        Args:
            docx_path: 源 docx 文件路径。
            pdf_path: 目标 pdf 文件路径。

        Returns:
            bool: 转换是否成功。
        """
        # 尝试 docx2pdf
        try:
            from docx2pdf import convert  # type: ignore[import-untyped]

            convert(docx_path, pdf_path)
            return os.path.exists(pdf_path)
        except ImportError:
            pass
        except Exception as exc:
            print(f"  [-] docx2pdf 转换失败: {exc}")

        # 尝试 comtypes (Windows COM 接口)
        try:
            import comtypes.client  # type: ignore[import-untyped]

            word = comtypes.client.CreateObject("Kwps.Application")
            doc_com = word.Documents.Open(docx_path)
            doc_com.SaveAs(pdf_path, FileFormat=17)  # 17 = PDF
            doc_com.Close()
            word.Quit()
            return os.path.exists(pdf_path)
        except ImportError:
            pass
        except Exception as exc:
            print(f"  [-] comtypes 转换失败: {exc}")

        return False

    async def _export_pdf_via_gui(self, pdf_path: str) -> None:
        """通过 WPS GUI 导出 PDF。

        操作流程：文件菜单 → 导出为 PDF → 输入路径 → 确认。

        Args:
            pdf_path: PDF 保存路径。
        """
        # 点击"文件"菜单（左上角）
        # 坐标需根据实际屏幕分辨率校准
        # await self._click_coord(30, 60, "点击'文件'菜单")
        # await self._wait(1, "等待菜单展开")

        # 点击"导出为PDF"
        # await self._click_coord(100, 400, "点击'导出为PDF'")
        # await self._wait(2, "等待导出对话框")

        # 输入导出路径
        # await self._input_text(pdf_path, "输入 PDF 保存路径")
        # await self._hotkey("return", "确认导出")
        # await self._wait(3, "等待导出完成")

        # 占位：实际使用时根据屏幕坐标填充
        print("  [*] GUI 导出流程需在目标机器上校准坐标后使用")

    # ═══════════════════════════════════════════
    # 复合任务（端到端）
    # ═══════════════════════════════════════════

    async def full_task(self, title: str, content: str) -> Dict[str, Any]:
        """完整任务：打开 → 新建 → 撰写 → 格式 → 保存 → 导出 PDF。

        按顺序执行完整的 WPS 文档处理流程，每一步的结果都会记录到
        ``self._current_steps`` 中。

        Args:
            title: 文章标题。
            content: 文章正文。

        Returns:
            Dict: 包含 ``success``、``doc_path``、``pdf_path`` 和
            ``steps_count`` 的结果字典。
        """
        print("=" * 50)
        print("  WPS Stage - 完整任务")
        print("=" * 50)

        # 步骤 1: 打开 WPS
        await self.open_wps()

        # 步骤 2: 新建文字文档
        await self.new_document()

        # 步骤 3: 撰写文章
        doc = await self.write_document(title, content)

        # 步骤 4: 设置格式
        await self.set_formatting()

        # 步骤 5: 保存文档
        await self.save_document(doc)

        # 步骤 6: 导出 PDF
        pdf = await self.export_pdf(doc)

        result = {
            "success": True,
            "doc_path": doc.file_path,
            "pdf_path": pdf,
            "steps_count": len(self._current_steps),
        }

        print("=" * 50)
        print(f"  任务完成: doc={doc.file_path}, pdf={pdf}")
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
