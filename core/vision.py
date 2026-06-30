"""视觉感知模块：屏幕状态检测和UI元素识别。

``VisionPerceptor`` 基于 Playwright 的 accessibility tree 和页面截图，
提供页面状态检测、UI 元素定位和感知结果聚合能力。

当前版本使用 Playwright 原生 API（accessibility snapshot、selectors）
实现元素识别；OCR 为可选扩展，当 ``use_ocr=True`` 时可用于辅助识别
图片中的文字。

Usage:
    perceptor = VisionPerceptor(use_ocr=False)
    result = await perceptor.perceive(page)
    print(result.page_state, len(result.elements))
    element = await perceptor.find_element("写文章按钮", page)
"""

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from loguru import logger


class PageState(Enum):
    """页面状态枚举。

    Attributes:
        NORMAL: 页面正常，可操作。
        LOADING: 页面正在加载中。
        ERROR: 页面出现错误（如 500、404 等）。
        POPUP: 检测到弹窗遮挡。
        LOGIN_REQUIRED: 需要登录才能继续。
        NOT_FOUND: 页面内容未找到（如 404 或空结果）。
    """

    NORMAL = "normal"
    LOADING = "loading"
    ERROR = "error"
    POPUP = "popup"
    LOGIN_REQUIRED = "login_required"
    NOT_FOUND = "not_found"


@dataclass
class Element:
    """UI 元素描述。

    Attributes:
        description: 元素的自然语言描述。
        selector: 可用于 Playwright 操作的选择器字符串。
        element_type: 元素类型，如 ``button``、``input``、``link``、``heading`` 等。
        text: 元素上显示的文本内容。
        bounding_box: 元素的屏幕坐标和尺寸，格式为
            ``{"x": float, "y": float, "width": float, "height": float}``。
    """

    description: str
    selector: str
    element_type: str
    text: str = ""
    bounding_box: Optional[dict] = None

    def to_dict(self) -> dict:
        """将元素序列化为字典。"""
        return {
            "description": self.description,
            "selector": self.selector,
            "element_type": self.element_type,
            "text": self.text,
            "bounding_box": self.bounding_box,
        }


@dataclass
class PerceptionResult:
    """页面感知结果。

    Attributes:
        page_state: 当前页面整体状态。
        elements: 识别到的 UI 元素列表。
        current_url: 当前页面 URL。
        page_title: 页面标题。
        error_message: 检测到的错误信息（如果有）。
        popup_detected: 是否检测到弹窗。
    """

    page_state: PageState
    elements: List[Element] = field(default_factory=list)
    current_url: str = ""
    page_title: str = ""
    error_message: str = ""
    popup_detected: bool = False

    def to_dict(self) -> dict:
        """将感知结果序列化为字典。"""
        return {
            "page_state": self.page_state.value,
            "elements": [e.to_dict() for e in self.elements],
            "current_url": self.current_url,
            "page_title": self.page_title,
            "error_message": self.error_message,
            "popup_detected": self.popup_detected,
        }


class VisionPerceptor:
    """视觉感知器（基于 Playwright）。

    通过 Playwright 的 accessibility snapshot、页面 DOM 查询和截图分析，
    提供对当前页面状态的全面感知。

    Args:
        use_ocr: 是否启用 OCR 辅助识别，默认 ``False``。需要额外安装
            paddleocr 或 easyocr。
    """

    def __init__(self, use_ocr: bool = False) -> None:
        self.use_ocr = use_ocr
        self._ocr_engine: Optional[Any] = None
        logger.info(f"VisionPerceptor initialized: use_ocr={use_ocr}")

    async def perceive(self, page: Any) -> PerceptionResult:
        """感知当前页面状态。

        综合使用 accessibility snapshot、页面基本信息和弹窗检测，
        返回当前页面的完整感知结果。

        Args:
            page: Playwright ``Page`` 实例。

        Returns:
            ``PerceptionResult`` 实例。
        """
        result = PerceptionResult(
            page_state=PageState.NORMAL,
        )

        try:
            # 获取页面基本信息
            result.current_url = page.url
            result.page_title = await page.title()
        except Exception as exc:
            logger.warning(f"Failed to get page basic info: {exc}")

        # 检测页面状态
        result.page_state = await self.detect_state(page)

        # 提取页面元素
        result.elements = await self._extract_elements(page)

        # 检测弹窗
        result.popup_detected = await self._detect_popup(page)
        if result.popup_detected:
            result.page_state = PageState.POPUP

        logger.info(
            f"Perceived page: url={result.current_url[:60]}, "
            f"state={result.page_state.value}, elements={len(result.elements)}"
        )
        return result

    async def find_element(self, description: str, page: Any) -> Optional[Element]:
        """根据自然语言描述查找元素。

        依次尝试以下策略：
        1. 按文本内容查找（精确/模糊匹配）。
        2. 按 ARIA role + accessible name 查找。
        3. 按 placeholder / label 查找（input 元素）。

        Args:
            description: 元素的自然语言描述，例如 "写文章按钮"。
            page: Playwright ``Page`` 实例。

        Returns:
            匹配到的 ``Element``，未找到时返回 ``None``。
        """
        logger.debug(f"Finding element by description: '{description}'")

        # 策略1: 文本查找
        element = await self.find_by_text(description, page)
        if element is not None:
            return element

        # 策略2: 常见 role + name 组合
        role_mapping = {
            "按钮": "button",
            "输入框": "textbox",
            "链接": "link",
            "菜单": "menu",
            "搜索框": "searchbox",
            "复选框": "checkbox",
            "单选框": "radio",
            "下拉框": "combobox",
        }
        for keyword, role in role_mapping.items():
            if keyword in description:
                name = description.replace(keyword, "").strip()
                element = await self.find_by_role(role, name or description, page)
                if element is not None:
                    return element

        # 策略3: 按 placeholder / label 查找 input
        try:
            locator = page.locator(f"input[placeholder*='{description}'], textarea[placeholder*='{description}']").first
            if await locator.count() > 0:
                bbox = await locator.bounding_box()
                tag_name = await locator.evaluate("el => el.tagName.toLowerCase()")
                text = await locator.input_value() or ""
                return Element(
                    description=description,
                    selector=f"input[placeholder*='{description}']",
                    element_type=tag_name,
                    text=text,
                    bounding_box=bbox,
                )
        except Exception:
            pass

        logger.debug(f"Element not found: '{description}'")
        return None

    async def detect_state(self, page: Any) -> PageState:
        """检测当前页面状态。

        通过检查 URL、页面标题、特定 DOM 元素来判断页面状态。

        Args:
            page: Playwright ``Page`` 实例。

        Returns:
            ``PageState`` 枚举值。
        """
        try:
            url = page.url
            title = await page.title()

            # 检查加载状态
            ready_state = await page.evaluate("() => document.readyState")
            if ready_state != "complete":
                return PageState.LOADING

            # 检查 404 / NOT_FOUND
            if "404" in title or "Not Found" in title or "找不到" in title:
                return PageState.NOT_FOUND

            # 检查登录要求
            login_indicators = [
                "登录", "login", "sign in", "Sign In", "请登录",
                "账号密码登录", "手机号登录",
            ]
            for indicator in login_indicators:
                try:
                    count = await page.locator(f"text='{indicator}'").count()
                    if count > 0:
                        # 进一步确认：检查是否有登录表单
                        form_count = await page.locator("input[type='password']").count()
                        if form_count > 0:
                            return PageState.LOGIN_REQUIRED
                except Exception:
                    continue

            # 检查错误页面
            error_indicators = ["500", "Internal Server Error", "服务出错", "系统繁忙"]
            for indicator in error_indicators:
                if indicator in title:
                    return PageState.ERROR

            # 检查弹窗
            popup_count = await self._detect_popup(page)
            if popup_count:
                return PageState.POPUP

            return PageState.NORMAL

        except Exception as exc:
            logger.warning(f"Error detecting page state: {exc}")
            return PageState.ERROR

    async def find_by_text(self, text: str, page: Any) -> Optional[Element]:
        """根据文本查找元素。

        优先精确匹配，其次模糊匹配。

        Args:
            text: 目标文本。
            page: Playwright ``Page`` 实例。

        Returns:
            匹配到的 ``Element``，未找到时返回 ``None``。
        """
        strategies = [
            f"text='{text}'",  # 精确匹配
            f"text=/{text}/i",  # 不区分大小写
            f"button:has-text('{text}')",
            f"a:has-text('{text}')",
            f"[value='{text}']",
            f"[aria-label='{text}']",
        ]

        for selector in strategies:
            try:
                locator = page.locator(selector).first
                count = await locator.count()
                if count > 0:
                    bbox = await locator.bounding_box()
                    tag = await locator.evaluate("el => el.tagName.toLowerCase()")
                    el_text = await locator.text_content() or ""
                    # 构建稳定的 selector
                    stable_selector = await self._build_stable_selector(locator)
                    return Element(
                        description=text,
                        selector=stable_selector or selector,
                        element_type=tag,
                        text=el_text.strip(),
                        bounding_box=bbox,
                    )
            except Exception:
                continue

        return None

    async def find_by_role(self, role: str, name: str, page: Any) -> Optional[Element]:
        """根据 ARIA role 和 accessible name 查找元素。

        Args:
            role: ARIA role，如 ``button``、``textbox``。
            name: Accessible name，即元素的可访问名称。
            page: Playwright ``Page`` 实例。

        Returns:
            匹配到的 ``Element``，未找到时返回 ``None``。
        """
        try:
            locator = page.get_by_role(role, name=name)
            count = await locator.count()
            if count > 0:
                first = locator.first
                bbox = await first.bounding_box()
                text = await first.text_content() or ""
                selector = f"[role='{role}'][aria-label='{name}'], [role='{role}']:has-text('{name}')"
                return Element(
                    description=f"{name} ({role})",
                    selector=selector,
                    element_type=role,
                    text=text.strip(),
                    bounding_box=bbox,
                )
        except Exception:
            pass

        # 回退：使用通用 role 选择器
        try:
            locator = page.locator(f"[role='{role}']").filter(has_text=name).first
            count = await locator.count()
            if count > 0:
                bbox = await locator.bounding_box()
                text = await locator.text_content() or ""
                return Element(
                    description=f"{name} ({role})",
                    selector=f"[role='{role}']:has-text('{name}')",
                    element_type=role,
                    text=text.strip(),
                    bounding_box=bbox,
                )
        except Exception:
            pass

        return None

    async def _extract_elements(self, page: Any) -> List[Element]:
        """提取页面上所有交互元素。

        基于 Playwright 的 accessibility tree 提取可交互元素。

        Args:
            page: Playwright ``Page`` 实例。

        Returns:
            ``Element`` 列表。
        """
        elements: List[Element] = []
        interactive_roles = {
            "button", "link", "textbox", "checkbox", "radio",
            "combobox", "searchbox", "menuitem", "tab", "treeitem",
            "spinbutton", "slider", "switch",
        }

        try:
            # 使用 accessibility snapshot 获取结构化信息
            snapshot = await page.accessibility.snapshot()
            if snapshot:
                elements = self._parse_snapshot(snapshot, interactive_roles)
        except Exception as exc:
            logger.warning(f"Accessibility snapshot failed: {exc}")

        # 如果 snapshot 没有获取到足够元素，回退到 DOM 查询
        if len(elements) < 3:
            try:
                dom_elements = await page.query_selector_all(
                    "button, a, input, textarea, select, [role='button'], [role='link'], [onclick]"
                )
                for idx, el in enumerate(dom_elements):
                    try:
                        tag = await el.evaluate("e => e.tagName.toLowerCase()")
                        text = await el.text_content() or ""
                        placeholder = await el.get_attribute("placeholder") or ""
                        el_id = await el.get_attribute("id") or ""
                        cls = await el.get_attribute("class") or ""
                        role = await el.get_attribute("role") or ""

                        description = text.strip() or placeholder or el_id or f"{tag}_{idx}"

                        # 构建选择器
                        if el_id:
                            selector = f"#{el_id}"
                        elif cls:
                            selector = f".{cls.split()[0]}"
                        elif role:
                            selector = f"[role='{role}']"
                        else:
                            selector = f"{tag}:nth-of-type({idx + 1})"

                        bbox = await el.bounding_box()
                        elements.append(Element(
                            description=description,
                            selector=selector,
                            element_type=role or tag,
                            text=text.strip(),
                            bounding_box=bbox,
                        ))
                    except Exception:
                        continue
            except Exception as exc:
                logger.warning(f"DOM fallback extraction failed: {exc}")

        return elements

    def _parse_snapshot(
        self, node: dict, interactive_roles: set[str], elements: Optional[List[Element]] = None
    ) -> List[Element]:
        """递归解析 accessibility snapshot 节点。

        Args:
            node: accessibility tree 节点。
            interactive_roles: 需要收集的可交互 role 集合。
            elements: 递归过程中累积的元素列表。

        Returns:
            解析出的 ``Element`` 列表。
        """
        if elements is None:
            elements = []

        role = node.get("role", "")
        name = node.get("name", "")

        if role in interactive_roles and name:
            bbox = node.get("boundingBox")
            py_bbox = None
            if bbox:
                py_bbox = {
                    "x": bbox.get("x", 0),
                    "y": bbox.get("y", 0),
                    "width": bbox.get("width", 0),
                    "height": bbox.get("height", 0),
                }
            elements.append(Element(
                description=name,
                selector=f"[role='{role}'][aria-label='{name}']",
                element_type=role,
                text=name,
                bounding_box=py_bbox,
            ))

        # 递归处理子节点
        for child in node.get("children", []):
            self._parse_snapshot(child, interactive_roles, elements)

        return elements

    async def _detect_popup(self, page: Any) -> bool:
        """检测页面上是否存在弹窗。

        通过检测常见弹窗特征（modal、dialog、toast 等）来判断。

        Args:
            page: Playwright ``Page`` 实例。

        Returns:
            是否检测到弹窗。
        """
        popup_selectors = [
            "[role='dialog']",
            "[role='alertdialog']",
            ".modal",
            ".popup",
            ".ant-modal",
            ".el-dialog",
            ".chakra-modal",
            ".MuiDialog-root",
            ".toast",
            ".notification",
        ]

        for selector in popup_selectors:
            try:
                count = await page.locator(selector).count()
                if count > 0:
                    visible = await page.locator(selector).first.is_visible()
                    if visible:
                        return True
            except Exception:
                continue

        return False

    async def _build_stable_selector(self, locator: Any) -> Optional[str]:
        """尝试为定位器构建一个稳定的选择器。

        优先使用 id，其次 class，最后返回 None 让调用方使用原始选择器。

        Args:
            locator: Playwright ``Locator`` 实例。

        Returns:
            稳定的选择器字符串，或 ``None``。
        """
        try:
            el_id = await locator.get_attribute("id")
            if el_id:
                return f"#{el_id}"

            cls = await locator.get_attribute("class")
            if cls:
                first_cls = cls.split()[0]
                return f".{first_cls}"

            role = await locator.get_attribute("role")
            if role:
                return f"[role='{role}']"
        except Exception:
            pass

        return None
