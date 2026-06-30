"""错误检测与恢复模块。

当任务执行失败时，``ErrorDetector`` 负责识别错误类型，
``RecoveryStrategy`` 负责执行针对性的恢复操作。

两个类协同工作，形成一个完整的错误处理闭环：

1. 执行器捕获异常 → 2. ErrorDetector 识别错误类型 → 3. RecoveryStrategy 尝试恢复

Usage:
    detector = ErrorDetector()
    error_info = detector.detect(exception, page_state)

    strategy = RecoveryStrategy()
    recovered = await strategy.recover(error_info, executor, context)
"""

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from loguru import logger

from core.vision import PageState


class ErrorType(Enum):
    """可识别的错误类型。

    Attributes:
        ELEMENT_NOT_FOUND: 目标元素未找到。
        TIMEOUT: 操作超时。
        STALE_ELEMENT: 元素已过期（DOM 变化后引用失效）。
        POPUP_BLOCKED: 弹窗遮挡导致操作失败。
        LOGIN_EXPIRED: 登录态过期或需要重新登录。
        NETWORK_ERROR: 网络错误（DNS、连接中断等）。
        UNKNOWN: 未知错误类型。
    """

    ELEMENT_NOT_FOUND = "element_not_found"
    TIMEOUT = "timeout"
    STALE_ELEMENT = "stale_element"
    POPUP_BLOCKED = "popup_blocked"
    LOGIN_EXPIRED = "login_expired"
    NETWORK_ERROR = "network_error"
    UNKNOWN = "unknown"


@dataclass
class ErrorInfo:
    """错误信息。

    Attributes:
        error_type: 错误类型。
        message: 错误描述信息。
        screenshot_path: 出错时的截图路径。
        page_state: 出错时的页面状态。
    """

    error_type: ErrorType
    message: str
    screenshot_path: str
    page_state: PageState


class RecoveryStrategy:
    """恢复策略集合。

    针对每种 ``ErrorType`` 提供专门的恢复处理逻辑。
    所有恢复方法都返回 ``bool`` 表示恢复是否成功。

    Args:
        max_scroll_attempts: 元素未找到时的最大滚动尝试次数，默认 3。
        default_wait: 默认等待时间（秒），默认 5。
    """

    def __init__(
        self, max_scroll_attempts: int = 3, default_wait: float = 5.0
    ) -> None:
        self.max_scroll_attempts = max_scroll_attempts
        self.default_wait = default_wait
        self.strategies = {
            ErrorType.ELEMENT_NOT_FOUND: self._handle_element_not_found,
            ErrorType.TIMEOUT: self._handle_timeout,
            ErrorType.STALE_ELEMENT: self._handle_stale_element,
            ErrorType.POPUP_BLOCKED: self._handle_popup,
            ErrorType.LOGIN_EXPIRED: self._handle_login_expired,
            ErrorType.NETWORK_ERROR: self._handle_network_error,
        }

    async def recover(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """尝试恢复指定的错误。

        根据 ``error.error_type`` 分发到对应的恢复处理器。
        如果错误类型没有对应的处理器，则返回 ``False``。

        Args:
            error: ``ErrorInfo`` 错误信息。
            executor: 执行器实例（BrowserExecutor 或 DesktopExecutor）。
            context: 执行上下文。

        Returns:
            ``True`` 表示恢复成功，可以继续执行；
            ``False`` 表示恢复失败，需要上层重新规划或终止任务。
        """
        handler = self.strategies.get(error.error_type)
        if handler is None:
            logger.warning(f"No recovery strategy for {error.error_type.value}")
            return False

        logger.info(f"Attempting recovery for {error.error_type.value}: {error.message[:100]}")
        try:
            success = await handler(error, executor, context)
            if success:
                logger.info(f"Recovery succeeded for {error.error_type.value}")
            else:
                logger.warning(f"Recovery failed for {error.error_type.value}")
            return success
        except Exception as exc:
            logger.error(f"Recovery handler raised exception: {exc}")
            return False

    async def _handle_element_not_found(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理元素未找到：滚动查找、文本搜索、等待后重试。

        恢复策略：
        1. 向下滚动页面多次，尝试让目标元素进入视口。
        2. 如果滚动后仍未找到，等待页面稳定后再次尝试。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复。
        """
        page = getattr(context, "page", None) or getattr(executor, "page", None)
        if page is None:
            return False

        for attempt in range(self.max_scroll_attempts):
            try:
                # 向下滚动
                await page.evaluate("window.scrollBy(0, 500)")
                await asyncio.sleep(1)
                logger.debug(f"Scrolled down (attempt {attempt + 1})")
            except Exception as exc:
                logger.warning(f"Scroll failed: {exc}")
                break

        # 最后等待页面稳定
        await asyncio.sleep(self.default_wait)
        return True

    async def _handle_timeout(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理超时：延长等待、检查网络、刷新页面。

        恢复策略：
        1. 等待页面加载完成。
        2. 检查页面是否已加载（如果不是 LOADING 状态，说明只是慢）。
        3. 如果页面处于错误状态，尝试刷新。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复。
        """
        page = getattr(context, "page", None) or getattr(executor, "page", None)
        if page is None:
            # 没有页面可恢复，只是等待
            await asyncio.sleep(self.default_wait)
            return True

        # 检查页面当前状态
        try:
            ready_state = await page.evaluate("() => document.readyState")
            if ready_state == "complete":
                # 页面已加载完成，只是操作慢
                await asyncio.sleep(self.default_wait)
                return True
            else:
                # 页面仍在加载，继续等待
                await asyncio.sleep(self.default_wait * 2)
                return True
        except Exception:
            # 页面可能已崩溃，尝试刷新
            try:
                await page.reload(wait_until="networkidle", timeout=30000)
                return True
            except Exception as exc:
                logger.error(f"Page reload failed: {exc}")
                return False

    async def _handle_stale_element(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理元素过期（DOM 变化后引用失效）：重新定位。

        恢复策略：等待页面稳定后重新尝试操作。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复。
        """
        # DOM 已变化，等待稳定后重试
        await asyncio.sleep(self.default_wait)
        logger.info("Waited for DOM stabilization after stale element")
        return True

    async def _handle_popup(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理弹窗：关闭弹窗或确认。

        恢复策略：
        1. 查找关闭按钮（常见选择器）。
        2. 查找取消按钮。
        3. 按 Escape 键关闭。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复。
        """
        page = getattr(context, "page", None) or getattr(executor, "page", None)
        if page is None:
            return False

        close_selectors = [
            ".ant-modal-close", ".el-dialog__close", ".chakra-modal__close-btn",
            ".modal-close", ".close", ".btn-close",
            "[aria-label='Close']", "[aria-label='关闭']",
            ".cancel", ".btn-cancel", "button:has-text('取消')",
            "button:has-text('Close')", "button:has-text('×')",
        ]

        for selector in close_selectors:
            try:
                locator = page.locator(selector).first
                if await locator.count() > 0 and await locator.is_visible():
                    await locator.click(timeout=5000)
                    logger.info(f"Closed popup via selector: {selector}")
                    return True
            except Exception:
                continue

        # 回退：按 Escape 键
        try:
            await page.keyboard.press("Escape")
            logger.info("Pressed Escape to close popup")
            return True
        except Exception as exc:
            logger.warning(f"Escape key failed: {exc}")
            return False

    async def _handle_login_expired(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理登录过期：重新登录。

        恢复策略：
        1. 检查是否有保存的凭据。
        2. 如果有，尝试自动登录。
        3. 如果没有，标记需要手动登录。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复（通常需要人工干预，返回 False 让上层处理）。
        """
        logger.warning("Login expired - manual re-login required")
        # 目前登录过期需要人工处理，返回 False 让 Agent 重新规划
        # 未来可以集成自动登录流程
        return False

    async def _handle_network_error(
        self, error: ErrorInfo, executor: Any, context: Any
    ) -> bool:
        """处理网络错误：检查网络、刷新页面。

        Args:
            error: 错误信息。
            executor: 执行器实例。
            context: 执行上下文。

        Returns:
            是否成功恢复。
        """
        page = getattr(context, "page", None) or getattr(executor, "page", None)
        if page is None:
            # 等待网络恢复
            await asyncio.sleep(self.default_wait * 2)
            return True

        try:
            await page.reload(wait_until="networkidle", timeout=30000)
            logger.info("Page reloaded after network error")
            return True
        except Exception as exc:
            logger.error(f"Network error recovery failed: {exc}")
            return False


class ErrorDetector:
    """错误检测器。

    从异常信息和页面状态推断错误类型。
    """

    def detect(self, exception: Exception, page_state: PageState) -> ErrorInfo:
        """从异常和页面状态判断错误类型。

        通过分析异常消息中的关键词和当前页面状态，推断最可能的错误类型。

        Args:
            exception: 捕获到的异常实例。
            page_state: 当前页面状态（由 ``VisionPerceptor.detect_state`` 提供）。

        Returns:
            ``ErrorInfo`` 实例。
        """
        exc_str = str(exception).lower()
        exc_type = type(exception).__name__

        # 检查超时相关
        if any(k in exc_str for k in ["timeout", "timed out", "time out"]) or \
           "timeout" in exc_type.lower():
            return ErrorInfo(
                error_type=ErrorType.TIMEOUT,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        # 检查元素未找到
        if any(k in exc_str for k in [
            "no element", "element not found", "unable to locate",
            "could not find", "not found", "selector", "no node found",
            "element could not",
        ]) or any(k in exc_type for k in ["notfound", "noselector"]):
            return ErrorInfo(
                error_type=ErrorType.ELEMENT_NOT_FOUND,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        # 检查元素过期
        if any(k in exc_str for k in ["stale", "detached", "removed from dom"]) or \
           "stale" in exc_type.lower():
            return ErrorInfo(
                error_type=ErrorType.STALE_ELEMENT,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        # 检查网络错误
        if any(k in exc_str for k in [
            "network", "net::", "err_internet", "dns", "connection",
            "refused", "reset", "aborted",
        ]) or any(k in exc_type for k in ["network", "connection", "http"]):
            return ErrorInfo(
                error_type=ErrorType.NETWORK_ERROR,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        # 根据页面状态推断
        if page_state == PageState.POPUP:
            return ErrorInfo(
                error_type=ErrorType.POPUP_BLOCKED,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        if page_state == PageState.LOGIN_REQUIRED:
            return ErrorInfo(
                error_type=ErrorType.LOGIN_EXPIRED,
                message=str(exception),
                screenshot_path="",
                page_state=page_state,
            )

        # 无法识别的错误
        return ErrorInfo(
            error_type=ErrorType.UNKNOWN,
            message=f"{exc_type}: {exception}",
            screenshot_path="",
            page_state=page_state,
        )
