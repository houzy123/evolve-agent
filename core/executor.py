"""动作执行器基类与具体实现。

该模块定义了 ``ActionExecutor`` 抽象基类，并提供了两个具体实现：

- ``BrowserExecutor``: 基于 Playwright 的浏览器自动化执行器，用于
  网页端操作（知乎等）。
- ``DesktopExecutor``: 基于 PyAutoGUI 的桌面自动化执行器，用于
  桌面客户端操作（WPS、微信等）。

Usage:
    executor = BrowserExecutor(headless=False, slow_mo=100)
    await executor.setup()
    result = await executor.execute(step, context)
    await executor.teardown()
"""

import asyncio
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, List, Optional

from loguru import logger

from core.metrics import MetricsTracker
from core.task_analyzer import Step


@dataclass
class ExecutionResult:
    """单步执行结果。

    Attributes:
        success: 步骤是否执行成功。
        message: 执行结果的描述信息。
        screenshot_path: 出错时的截图保存路径（如果启用了截图）。
        data: 额外的返回数据，格式由具体执行器决定。
    """

    success: bool
    message: str
    screenshot_path: str = ""
    data: Any = None


@dataclass
class Context:
    """执行上下文。

    在执行步骤时传递给执行器，包含操作所需的页面句柄、桌面句柄
    以及变量替换映射。

    Attributes:
        page: Playwright ``Page`` 实例（浏览器执行时使用）。
        desktop: 桌面自动化句柄（桌面执行时使用）。
        variables: 变量替换映射，键值对用于替换 ``Step.value`` 中的
            ``{{key}}`` 占位符。
    """

    page: Any = None
    desktop: Any = None
    variables: Optional[dict] = None

    def __post_init__(self) -> None:
        if self.variables is None:
            self.variables = {}

    def resolve_variables(self, text: str) -> str:
        """解析文本中的变量占位符。

        将 ``{{key}}`` 格式的占位符替换为 ``variables`` 中对应的值。

        Args:
            text: 包含占位符的原始文本。

        Returns:
            替换后的文本。
        """
        if not self.variables:
            return text
        resolved = text
        for key, value in self.variables.items():
            resolved = resolved.replace("{{" + key + "}}", str(value))
        return resolved


class ActionExecutor(ABC):
    """动作执行器抽象基类。

    所有具体执行器（浏览器、桌面）都必须继承此类并实现抽象方法。

    Args:
        metrics_tracker: 可选的 ``MetricsTracker`` 实例，用于记录执行指标。
    """

    def __init__(self, metrics_tracker: Optional[MetricsTracker] = None) -> None:
        self.metrics = metrics_tracker

    @abstractmethod
    async def execute(self, step: Step, context: Context) -> ExecutionResult:
        """执行一个步骤。

        Args:
            step: 要执行的操作步骤。
            context: 执行上下文。

        Returns:
            ``ExecutionResult`` 实例。
        """
        ...

    @abstractmethod
    async def setup(self) -> None:
        """初始化执行环境。

        在执行任务前调用，用于启动浏览器、初始化桌面连接等。
        """
        ...

    @abstractmethod
    async def teardown(self) -> None:
        """清理执行环境。

        在任务结束后调用，用于关闭浏览器、释放资源等。
        """
        ...

    def _resolve_value(self, step: Step, context: Context) -> str:
        """解析步骤中的变量占位符。

        Args:
            step: 操作步骤。
            context: 执行上下文。

        Returns:
            变量替换后的 ``step.value``。
        """
        return context.resolve_variables(step.value)


class BrowserExecutor(ActionExecutor):
    """浏览器执行器（基于 Playwright）。

    通过 Playwright 控制浏览器执行网页端的点击、输入、滚动等操作。

    Args:
        headless: 是否以无头模式启动浏览器，默认 ``False``。
        slow_mo: 每个操作之间的延迟（毫秒），默认 100。
        metrics_tracker: 可选的 ``MetricsTracker`` 实例。

    Attributes:
        playwright: Playwright 实例。
        browser: Browser 实例。
        page: 当前操作的 Page 实例。
    """

    def __init__(
        self,
        headless: bool = False,
        slow_mo: int = 100,
        storage_state: str = "",
        metrics_tracker: Optional[MetricsTracker] = None,
    ) -> None:
        super().__init__(metrics_tracker)
        self.headless = headless
        self.slow_mo = slow_mo
        self.storage_state = storage_state
        self.playwright: Any = None
        self.browser: Any = None
        self.page: Any = None

    async def setup(self) -> None:
        """启动浏览器。

        异步导入 Playwright 并启动 Chromium 浏览器实例。
        如果提供了 ``storage_state`` 路径，会在创建 context 时
        自动恢复之前的登录状态（cookies / localStorage）。

        Raises:
            ImportError: 当环境中没有安装 Playwright 时。
        """
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ImportError(
                "Playwright is required for BrowserExecutor. "
                "Install it with: pip install playwright && playwright install chromium"
            ) from exc

        logger.info(f"Starting browser: headless={self.headless}, slow_mo={self.slow_mo}ms")

        # 检查是否需要加载 storage_state
        import os
        ss_path = self.storage_state if (self.storage_state and os.path.exists(self.storage_state)) else None
        if ss_path:
            logger.info(f"Loading storage_state from: {ss_path}")

        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=self.headless,
            slow_mo=self.slow_mo,
        )

        context_options = {
            "viewport": {"width": 1280, "height": 800},
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        }
        if ss_path:
            context_options["storage_state"] = ss_path

        context = await self.browser.new_context(**context_options)
        self.page = await context.new_page()
        logger.info("Browser started successfully")

    async def teardown(self) -> None:
        """关闭浏览器并释放资源。"""
        logger.info("Closing browser...")
        try:
            if self.page:
                await self.page.close()
            if self.browser:
                await self.browser.close()
            if self.playwright:
                await self.playwright.stop()
        except Exception as exc:
            logger.warning(f"Error during browser teardown: {exc}")
        finally:
            self.page = None
            self.browser = None
            self.playwright = None
            logger.info("Browser closed")

    async def execute(self, step: Step, context: Context) -> ExecutionResult:
        """执行浏览器操作。

        根据 ``step.action`` 分发给对应的私有方法执行。

        Args:
            step: 操作步骤。
            context: 执行上下文，其中 ``context.page`` 将被优先使用。

        Returns:
            ``ExecutionResult`` 实例。
        """
        page = context.page or self.page
        if page is None:
            return ExecutionResult(
                success=False,
                message="No page available for browser execution",
            )

        # 变量替换
        value = self._resolve_value(step, context)

                # 修复：所有action都加target回退
        navigate_url = value or step.selector or step.target
        click_selector = step.selector or step.target  # 用target作为回退
        wait_condition = step.selector or step.target
        
        action_handlers = {
            "navigate": lambda: self._execute_navigate(navigate_url, step.timeout),
            "click": lambda: self._execute_click(click_selector, step.timeout),
            "input": lambda: self._execute_input(step.selector, value, step.timeout),
            "scroll": lambda: self._execute_scroll(step.selector, step.target, 500),
            "wait": lambda: self._execute_wait(wait_condition, step.timeout),
            "hotkey": lambda: self._execute_hotkey(step.target.split("+") if step.target else []),
            "screenshot": lambda: self._execute_screenshot(value or "./screenshot.png"),
            "upload": lambda: self._execute_upload(step.selector, value),
        }

        handler = action_handlers.get(step.action)
        if handler is None:
            return ExecutionResult(
                success=False,
                message=f"Unknown action: {step.action}",
            )

        try:
            result = await handler()
            logger.info(f"Executed [{step.action}] on '{step.target}': {result.message}")
            return result
        except Exception as exc:
            error_msg = f"{step.action} failed on '{step.target}': {exc}"
            logger.error(error_msg)
            # 出错时尝试截图
            screenshot_path = ""
            try:
                screenshot_path = f"./screenshots/error_{step.action}_{id(exc)}.png"
                os.makedirs(os.path.dirname(screenshot_path), exist_ok=True)
                await page.screenshot(path=screenshot_path)
            except Exception:
                pass
            return ExecutionResult(
                success=False,
                message=error_msg,
                screenshot_path=screenshot_path,
            )

    async def _execute_navigate(self, url: str, timeout: int) -> ExecutionResult:
        """导航到指定 URL。"""
        if not url:
            return ExecutionResult(success=False, message="Navigate failed: URL is empty")
        
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        
        await self.page.goto(url, timeout=timeout * 1000, wait_until="networkidle")
        return ExecutionResult(success=True, message=f"Navigated to {url}")

    async def _execute_click(self, selector: str, timeout: int) -> ExecutionResult:
        """点击指定元素。支持CSS选择器、文本匹配、role匹配。"""
        if not selector:
            return ExecutionResult(success=False, message="Click failed: selector is empty")
        
        # 判断是否是有效CSS选择器
        is_css = any(c in selector for c in "#.[='") or selector.startswith(("div", "span", "button", "a[", "[class", "[data", "text=", "xpath="))
        
        try:
            if is_css:
                # CSS选择器路径
                await self.page.locator(selector).first.click(timeout=timeout * 1000)
            else:
                # 文本/描述路径：先get_by_text，再get_by_role
                try:
                    await self.page.get_by_text(selector, exact=False).first.click(timeout=timeout * 1000)
                except Exception:
                    await self.page.get_by_role("button", name=selector).first.click(timeout=timeout * 1000)
        except Exception as exc:
            # 最终回退：尝试通用文本匹配
            try:
                await self.page.locator(f"text={selector}").first.click(timeout=5000)
            except Exception:
                raise exc
        
        return ExecutionResult(success=True, message=f"Clicked: {selector}")

    async def _execute_input(self, selector: str, value: str, timeout: int) -> ExecutionResult:
        """在输入框中输入内容。

        先清空再输入，确保不会有残留内容。

        Args:
            selector: 输入框选择器。
            value: 输入内容。
            timeout: 超时（秒）。

        Returns:
            ``ExecutionResult``。
        """
        locator = self.page.locator(selector).first
        await locator.fill("", timeout=timeout * 1000)
        await locator.fill(value, timeout=timeout * 1000)
        return ExecutionResult(success=True, message=f"Input '{value}' into {selector}")

    async def _execute_scroll(self, selector: str, direction: str, amount: int) -> ExecutionResult:
        """滚动页面或元素。

        Args:
            selector: 要滚动的元素选择器，为空时滚动整个页面。
            direction: 滚动方向描述，如 "向下滚动 500px"。
            amount: 滚动距离（像素）。

        Returns:
            ``ExecutionResult``。
        """
        # 解析方向
        if "上" in direction or "up" in direction.lower():
            amount = -abs(amount)
        elif "下" in direction or "down" in direction.lower():
            amount = abs(amount)
        elif "左" in direction or "left" in direction.lower():
            amount = -abs(amount)
        elif "右" in direction or "right" in direction.lower():
            amount = abs(amount)

        if selector:
            # 滚动特定元素
            await self.page.locator(selector).first.evaluate(
                f"el => el.scrollBy(0, {amount})"
            )
        else:
            # 滚动整个页面
            await self.page.evaluate(f"window.scrollBy(0, {amount})")

        return ExecutionResult(success=True, message=f"Scrolled: {direction}")

    async def _execute_wait(self, condition: str, timeout: int) -> ExecutionResult:
        """等待某个条件。

        如果 ``condition`` 以 ``http`` 开头，视为等待导航；
        如果包含 CSS 选择器特征，视为等待元素出现；
        否则视为固定时间等待。

        Args:
            condition: 等待条件。
            timeout: 超时（秒）。

        Returns:
            ``ExecutionResult``。
        """
        if condition.startswith(("http://", "https://")):
            await self.page.wait_for_url(condition, timeout=timeout * 1000)
        elif any(c in condition for c in "#.[="):
            # 看起来是选择器
            await self.page.locator(condition).first.wait_for(
                state="visible", timeout=timeout * 1000
            )
        else:
            # 固定时间等待
            wait_seconds = min(timeout, 30)  # 最多等 30 秒
            await asyncio.sleep(wait_seconds)

        return ExecutionResult(success=True, message=f"Waited for: {condition}")

    async def _execute_hotkey(self, keys: List[str]) -> ExecutionResult:
        """按下快捷键组合。

        Args:
            keys: 按键列表，如 ``["Control", "a"]``。

        Returns:
            ``ExecutionResult``。
        """
        if not keys:
            return ExecutionResult(success=False, message="No keys specified for hotkey")

        # 标准化按键名称
        key_map = {
            "ctrl": "Control",
            "control": "Control",
            "alt": "Alt",
            "shift": "Shift",
            "cmd": "Meta",
            "command": "Meta",
            "meta": "Meta",
            "enter": "Enter",
            "return": "Enter",
            "esc": "Escape",
            "escape": "Escape",
            "tab": "Tab",
            "space": " ",
        }
        normalized_keys = [key_map.get(k.lower(), k) for k in keys]

        await self.page.keyboard.press("+".join(normalized_keys))
        return ExecutionResult(success=True, message=f"Pressed hotkey: {'+'.join(keys)}")

    async def _execute_screenshot(self, path: str) -> ExecutionResult:
        """截图。

        Args:
            path: 截图保存路径。

        Returns:
            ``ExecutionResult``。
        """
        os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
        await self.page.screenshot(path=path, full_page=True)
        return ExecutionResult(success=True, message=f"Screenshot saved to {path}", data={"path": path})

    async def _execute_upload(self, selector: str, file_path: str) -> ExecutionResult:
        """上传文件。

        Args:
            selector: 文件输入框选择器。
            file_path: 要上传的文件路径。

        Returns:
            ``ExecutionResult``。
        """
        if not os.path.exists(file_path):
            return ExecutionResult(success=False, message=f"File not found: {file_path}")

        await self.page.locator(selector).first.set_input_files(file_path)
        return ExecutionResult(success=True, message=f"Uploaded {file_path} to {selector}")


class DesktopExecutor(ActionExecutor):
    """桌面执行器（基于 PyAutoGUI，用于 WPS/微信等客户端）。

    通过 PyAutoGUI 控制鼠标和键盘，操作桌面应用程序。
    当前为骨架实现，后续需根据具体桌面应用需求完善。

    Args:
        metrics_tracker: 可选的 ``MetricsTracker`` 实例。
    """

    def __init__(self, metrics_tracker: Optional[MetricsTracker] = None) -> None:
        super().__init__(metrics_tracker)
        self._pyautogui: Any = None

    async def setup(self) -> None:
        """初始化桌面自动化环境。

        导入 PyAutoGUI 并设置安全参数（失败安全、暂停时间）。
        """
        try:
            import pyautogui
            self._pyautogui = pyautogui
            self._pyautogui.FAILSAFE = True
            self._pyautogui.PAUSE = 0.5
            logger.info("DesktopExecutor initialized with PyAutoGUI")
        except ImportError as exc:
            raise ImportError(
                "PyAutoGUI is required for DesktopExecutor. "
                "Install it with: pip install pyautogui"
            ) from exc

    async def teardown(self) -> None:
        """清理桌面自动化环境。"""
        self._pyautogui = None
        logger.info("DesktopExecutor teardown complete")

    async def execute(self, step: Step, context: Context) -> ExecutionResult:
        """执行桌面操作。

        当前为骨架实现，根据 ``step.action`` 分发给对应的处理方法。

        Args:
            step: 操作步骤。
            context: 执行上下文。

        Returns:
            ``ExecutionResult``。
        """
        if self._pyautogui is None:
            return ExecutionResult(success=False, message="DesktopExecutor not initialized")

        value = self._resolve_value(step, context)

        # 同步 action handlers（PyAutoGUI 操作是同步的）
        sync_handlers = {
            "click": lambda: self._desktop_click(step.target, step.selector),
            "input": lambda: self._desktop_input(value),
            "hotkey": lambda: self._desktop_hotkey(step.selector),
            "screenshot": lambda: self._desktop_screenshot(value or "./desktop_screenshot.png"),
        }

        # wait 是异步的（asyncio.sleep）
        if step.action == "wait":
            try:
                await asyncio.sleep(int(value or "5"))
                return ExecutionResult(success=True, message=f"Waited {value or 5}s")
            except Exception as exc:
                return ExecutionResult(success=False, message=f"Wait failed: {exc}")

        handler = sync_handlers.get(step.action)
        if handler is None:
            return ExecutionResult(
                success=False,
                message=f"DesktopExecutor: unsupported action '{step.action}'",
            )

        try:
            # 同步调用，不 await
            result = handler()
            return result if isinstance(result, ExecutionResult) else ExecutionResult(
                success=True, message=f"Executed {step.action}"
            )
        except Exception as exc:
            return ExecutionResult(
                success=False,
                message=f"Desktop {step.action} failed: {exc}",
            )

    def _desktop_click(self, target: str, selector: str) -> ExecutionResult:
        """在桌面坐标处点击。

        如果 ``selector`` 包含坐标（如 ``100,200``），直接在该位置点击；
        否则尝试通过图像识别定位。

        Args:
            target: 目标描述。
            selector: 坐标或图像路径。

        Returns:
            ``ExecutionResult``。
        """
        if "," in selector:
            try:
                x, y = map(int, selector.split(","))
                self._pyautogui.click(x, y)
                return ExecutionResult(success=True, message=f"Clicked at ({x}, {y})")
            except ValueError:
                pass

        # 尝试图像识别定位
        try:
            location = self._pyautogui.locateOnScreen(selector)
            if location:
                center = self._pyautogui.center(location)
                self._pyautogui.click(center)
                return ExecutionResult(
                    success=True,
                    message=f"Clicked on image '{target}' at {center}",
                )
        except Exception:
            pass

        return ExecutionResult(
            success=False,
            message=f"Could not locate click target: {target}",
        )

    def _desktop_input(self, text: str) -> ExecutionResult:
        """输入文本。

        Args:
            text: 要输入的文本。

        Returns:
            ``ExecutionResult``。
        """
        self._pyautogui.typewrite(text, interval=0.05)
        return ExecutionResult(success=True, message=f"Typed text: {text[:50]}...")

    def _desktop_hotkey(self, keys_desc: str) -> ExecutionResult:
        """按下快捷键。

        Args:
            keys_desc: 快捷键描述，如 ``ctrl+a``。

        Returns:
            ``ExecutionResult``。
        """
        keys = [k.strip() for k in keys_desc.split("+")]
        self._pyautogui.hotkey(*keys)
        return ExecutionResult(success=True, message=f"Pressed hotkey: {keys_desc}")

    def _desktop_screenshot(self, path: str) -> ExecutionResult:
        """截取桌面屏幕。

        Args:
            path: 截图保存路径。

        Returns:
            ``ExecutionResult``。
        """
        os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
        self._pyautogui.screenshot(path)
        return ExecutionResult(success=True, message=f"Desktop screenshot saved to {path}", data={"path": path})
