"""轻量验证器 (Verifier) — 截图+OCR验证关键步骤

核心设计：
- 只在关键步骤验证（不是每步都验证）
- 使用OCR本地模型（零Token消耗）
- 支持多种验证方式：文字存在、元素存在、URL匹配
- 验证失败时返回详细原因，供异常处理器使用

Usage::

    verifier = Verifier(executor)
    result = await verifier.verify("text_present", expected="发布成功")
    if result.success:
        print("验证通过")
    else:
        print(f"验证失败: {result.actual}")
"""

import asyncio
import io
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

# Agent集成（可选依赖）
try:
    from core.agents.agent_manager import AgentManager
    AGENT_AVAILABLE = True
except ImportError:
    AGENT_AVAILABLE = False


class VerifyType(Enum):
    """验证类型"""
    TEXT_PRESENT = "text_present"       # 页面包含某文字
    TEXT_ABSENT = "text_absent"         # 页面不包含某文字
    URL_CONTAINS = "url_contains"       # URL包含某字符串
    ELEMENT_EXISTS = "element_exists"   # 元素存在
    ELEMENT_VISIBLE = "element_visible" # 元素可见
    IMAGE_PRESENT = "image_present"     # 编辑器中有图片
    MODAL_ABSENT = "modal_absent"       # 没有弹窗遮挡


@dataclass
class VerifyResult:
    """验证结果"""
    success: bool
    verify_type: str
    expected: str
    actual: str = ""           # 实际检测到的内容
    screenshot_path: str = ""  # 验证时截图路径（失败时用于分析）
    confidence: float = 0.0    # 置信度（OCR时）


class Verifier:
    """轻量验证器 — 截图+OCR验证关键步骤

    验证方式（按优先级）：
    1. Playwright原生检查（最快，零截图）
    2. 页面内容搜索（快，零截图）
    3. 区域截图+OCR（中等，只截关键区域）
    4. 全页截图+OCR（最慢，只在必要时）

    Args:
        executor: BrowserExecutor或DesktopExecutor
        ocr_enabled: 是否启用OCR（默认True）
        screenshot_dir: 验证截图保存目录
    """

    def __init__(
        self,
        executor: Any,
        ocr_enabled: bool = True,
        screenshot_dir: str = "./output/verify_screenshots",
        agent_manager=None,
    ):
        self.executor = executor
        self.ocr_enabled = ocr_enabled
        self.screenshot_dir = Path(screenshot_dir)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.agent_manager = agent_manager
        self._ocr: Any = None
        self._verify_count = 0
        self._verify_pass = 0

    async def _get_ocr(self):
        """懒加载OCR模型"""
        if self._ocr is None and self.ocr_enabled:
            try:
                from paddleocr import PaddleOCR
                self._ocr = PaddleOCR(
                    use_angle_cls=True,
                    lang="ch",
                    show_log=False,
                    use_gpu=False,
                )
                logger.info("OCR模型加载完成")
            except ImportError:
                logger.warning("PaddleOCR未安装，OCR功能不可用。安装: pip install paddleocr")
                self.ocr_enabled = False
        return self._ocr

    async def verify(
        self,
        verify_type: VerifyType,
        expected: str,
        selector: str = "",
        region: Optional[Dict[str, int]] = None,
        take_screenshot: bool = True,
    ) -> VerifyResult:
        """执行验证

        Args:
            verify_type: 验证类型
            expected: 预期值
            selector: CSS选择器（用于ELEMENT验证）
            region: 截图区域 {x, y, width, height}（可选）
            take_screenshot: 是否保存验证截图

        Returns:
            VerifyResult
        """
        self._verify_count += 1
        verify_id = self._verify_count

        logger.debug(f"验证 #{verify_id}: {verify_type.value} = '{expected}'")

        # 根据验证类型分发
        handlers = {
            VerifyType.TEXT_PRESENT: self._verify_text_present,
            VerifyType.TEXT_ABSENT: self._verify_text_absent,
            VerifyType.URL_CONTAINS: self._verify_url_contains,
            VerifyType.ELEMENT_EXISTS: self._verify_element_exists,
            VerifyType.ELEMENT_VISIBLE: self._verify_element_visible,
            VerifyType.IMAGE_PRESENT: self._verify_image_present,
            VerifyType.MODAL_ABSENT: self._verify_modal_absent,
        }

        handler = handlers.get(verify_type)
        if handler is None:
            return VerifyResult(
                success=False,
                verify_type=verify_type.value,
                expected=expected,
                actual=f"未知的验证类型: {verify_type.value}",
            )

        try:
            result = await handler(expected, selector, region, take_screenshot, verify_id)

            # 如果传统验证失败，尝试Agent视觉验证
            if not result.success and self.agent_manager and self.agent_manager.is_available():
                print("  [Verifier] 传统验证失败，尝试Agent视觉验证...")
                screenshot = None
                try:
                    screenshot = await self.executor.page.screenshot()
                except Exception:
                    pass
                agent_result = await self.verify_with_agent(
                    verify_type.value.upper(), expected, screenshot
                )
                if agent_result:
                    print("  [Verifier] Agent验证通过")
                    self._verify_pass += 1
                    return VerifyResult(
                        success=True,
                        verify_type=verify_type.value,
                        expected=expected,
                        actual="Agent视觉验证通过",
                    )

            if result.success:
                self._verify_pass += 1
            return result
        except Exception as e:
            logger.error(f"验证异常: {e}")
            return VerifyResult(
                success=False,
                verify_type=verify_type.value,
                expected=expected,
                actual=f"验证异常: {str(e)}",
            )

    # ── 具体验证方法 ──────────────────────────────

    async def _verify_text_present(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证页面包含某文字"""
        # 方式1: 先尝试Playwright的page.content()（最快）
        if hasattr(self.executor, "page"):
            try:
                content = await self.executor.page.content()
                if expected in content:
                    return VerifyResult(
                        success=True,
                        verify_type=VerifyType.TEXT_PRESENT.value,
                        expected=expected,
                        actual=f"页面内容包含'{expected}'",
                    )
            except Exception:
                pass

        # 方式2: OCR识别（如果方式1失败且OCR可用）
        if self.ocr_enabled:
            screenshot_path = await self._take_screenshot(verify_id, region)
            ocr_text = await self._ocr_recognize(screenshot_path)

            if expected in ocr_text:
                return VerifyResult(
                    success=True,
                    verify_type=VerifyType.TEXT_PRESENT.value,
                    expected=expected,
                    actual=f"OCR识别到'{expected}'",
                    screenshot_path=screenshot_path if not take_screenshot else "",
                )
            else:
                return VerifyResult(
                    success=False,
                    verify_type=VerifyType.TEXT_PRESENT.value,
                    expected=expected,
                    actual=f"OCR未识别到'{expected}'，识别内容: {ocr_text[:200]}",
                    screenshot_path=screenshot_path,
                )

        # 方式3: 降级为URL检查
        if hasattr(self.executor, "page"):
            url = self.executor.page.url
            if expected in url:
                return VerifyResult(
                    success=True,
                    verify_type=VerifyType.TEXT_PRESENT.value,
                    expected=expected,
                    actual=f"URL包含'{expected}': {url}",
                )

        return VerifyResult(
            success=False,
            verify_type=VerifyType.TEXT_PRESENT.value,
            expected=expected,
            actual="无法验证文字存在（无OCR且无法获取页面内容）",
        )

    async def _verify_text_absent(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证页面不包含某文字"""
        result = await self._verify_text_present(expected, selector, region, take_screenshot, verify_id)
        # 取反
        result.success = not result.success
        result.verify_type = VerifyType.TEXT_ABSENT.value
        if result.success:
            result.actual = f"页面不包含'{expected}'"
        return result

    async def _verify_url_contains(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证URL包含某字符串"""
        if hasattr(self.executor, "page"):
            url = self.executor.page.url
            success = expected in url
            return VerifyResult(
                success=success,
                verify_type=VerifyType.URL_CONTAINS.value,
                expected=expected,
                actual=f"当前URL: {url}",
            )
        return VerifyResult(
            success=False,
            verify_type=VerifyType.URL_CONTAINS.value,
            expected=expected,
            actual="无法获取URL",
        )

    async def _verify_element_exists(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证元素存在"""
        sel = selector or expected
        if hasattr(self.executor, "page"):
            try:
                count = await self.executor.page.locator(sel).count()
                success = count > 0
                return VerifyResult(
                    success=success,
                    verify_type=VerifyType.ELEMENT_EXISTS.value,
                    expected=sel,
                    actual=f"找到{count}个元素" if success else "未找到元素",
                )
            except Exception as e:
                return VerifyResult(
                    success=False,
                    verify_type=VerifyType.ELEMENT_EXISTS.value,
                    expected=sel,
                    actual=f"检查失败: {str(e)}",
                )
        return VerifyResult(
            success=False,
            verify_type=VerifyType.ELEMENT_EXISTS.value,
            expected=sel,
            actual="无页面对象",
        )

    async def _verify_element_visible(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证元素可见"""
        sel = selector or expected
        if hasattr(self.executor, "page"):
            try:
                locator = self.executor.page.locator(sel).first
                visible = await locator.is_visible(timeout=5000)
                return VerifyResult(
                    success=visible,
                    verify_type=VerifyType.ELEMENT_VISIBLE.value,
                    expected=sel,
                    actual="元素可见" if visible else "元素不可见",
                )
            except Exception as e:
                return VerifyResult(
                    success=False,
                    verify_type=VerifyType.ELEMENT_VISIBLE.value,
                    expected=sel,
                    actual=f"检查失败: {str(e)}",
                )
        return VerifyResult(
            success=False,
            verify_type=VerifyType.ELEMENT_VISIBLE.value,
            expected=sel,
            actual="无页面对象",
        )

    async def _verify_image_present(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证编辑器中有图片"""
        img_selectors = [
            "[contenteditable='true'] img",
            ".DraftEditor-root img",
            ".public-DraftEditor-content img",
        ]
        for sel in img_selectors:
            result = await self._verify_element_exists("", sel, None, False, verify_id)
            if result.success:
                return VerifyResult(
                    success=True,
                    verify_type=VerifyType.IMAGE_PRESENT.value,
                    expected="编辑器中有图片",
                    actual=f"找到图片元素: {sel}",
                )
        return VerifyResult(
            success=False,
            verify_type=VerifyType.IMAGE_PRESENT.value,
            expected="编辑器中有图片",
            actual="未找到图片元素",
        )

    async def _verify_modal_absent(
        self, expected: str, selector: str, region, take_screenshot: bool, verify_id: int
    ) -> VerifyResult:
        """验证没有弹窗遮挡"""
        modal_selectors = [
            '[class*="Modal-backdrop"]',
            '[class*="modal-backdrop"]',
            '[class*="Modal-overlay"]',
        ]
        for sel in modal_selectors:
            result = await self._verify_element_exists("", sel, None, False, verify_id)
            if result.success:
                # 找到了弹窗 → 验证失败
                return VerifyResult(
                    success=False,
                    verify_type=VerifyType.MODAL_ABSENT.value,
                    expected="无弹窗",
                    actual=f"检测到弹窗: {sel}",
                )
        return VerifyResult(
            success=True,
            verify_type=VerifyType.MODAL_ABSENT.value,
            expected="无弹窗",
            actual="没有检测到弹窗",
        )

    # ── 工具方法 ──────────────────────────────

    async def _take_screenshot(
        self, verify_id: int, region: Optional[Dict[str, int]] = None
    ) -> str:
        """截图保存"""
        path = str(self.screenshot_dir / f"verify_{verify_id:03d}.png")

        if hasattr(self.executor, "page"):
            if region:
                # 区域截图
                await self.executor.page.screenshot(
                    path=path,
                    clip=region,
                )
            else:
                await self.executor.page.screenshot(path=path)
        else:
            # 桌面截图
            import pyautogui
            pyautogui.screenshot(path)

        return path

    async def _ocr_recognize(self, image_path: str) -> str:
        """OCR识别图片文字"""
        ocr = await self._get_ocr()
        if ocr is None:
            return ""

        try:
            # PaddleOCR是同步的，在线程池中运行
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(None, ocr.ocr, image_path, True)

            if result and result[0]:
                texts = []
                for line in result[0]:
                    if line:
                        texts.append(line[1][0])  # 提取文字
                return "\n".join(texts)
            return ""
        except Exception as e:
            logger.error(f"OCR识别失败: {e}")
            return ""

    async def verify_with_agent(self, verify_type: str, verify_value: str, screenshot: bytes = None) -> bool:
        """使用Agent进行视觉验证

        当传统验证方法失败时，调用Agent进行视觉理解验证。
        Agent可以识别弹窗、错误提示、页面状态等。

        Args:
            verify_type: 验证类型
            verify_value: 验证值
            screenshot: 屏幕截图（如不提供则自动截图）

        Returns:
            验证结果
        """
        if not self.agent_manager or not self.agent_manager.is_available():
            return False  # Agent不可用

        try:
            if screenshot is None:
                screenshot = await self.executor.page.screenshot()

            context = f"验证: {verify_type}={verify_value}"
            result = await self.agent_manager.perceive(screenshot, context)

            if result.get("status") == "ok":
                description = result.get("description", "")
                elements = result.get("elements", [])

                # 根据验证类型检查
                if verify_type == "TEXT_PRESENT":
                    return verify_value in description
                elif verify_type == "TEXT_ABSENT":
                    return verify_value not in description
                elif verify_type == "MODAL_ABSENT":
                    has_modal = any(
                        e.get("type") in ["modal", "popup", "dialog"]
                        for e in elements
                    )
                    return not has_modal
                elif verify_type == "ELEMENT_EXISTS":
                    return any(verify_value in str(e) for e in elements)

            return False
        except Exception as e:
            print(f"  [Agent验证] 失败: {e}")
            return False

    @property
    def stats(self) -> Dict[str, Any]:
        """验证统计"""
        return {
            "total": self._verify_count,
            "pass": self._verify_pass,
            "fail": self._verify_count - self._verify_pass,
            "pass_rate": self._verify_pass / self._verify_count if self._verify_count > 0 else 0,
        }
