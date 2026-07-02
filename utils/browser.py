"""Playwright浏览器工具封装

提供通用的浏览器管理器BrowserManager和知乎专用的ZhihuBrowser封装，
支持会话持久化、截图、登录状态检测等功能。
"""

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Optional, List, Dict, Any

from playwright.async_api import (
    async_playwright,
    Page,
    Browser,
    BrowserContext,
    Playwright,
)


class BrowserManager:
    """浏览器管理器 - 封装Playwright的生命周期管理

    支持:
    - 启动/关闭浏览器
    - 新建页面
    - 会话持久化（保存/加载storage_state）
    - 截图
    - 用户数据目录（持久化会话）
    """

    def __init__(
        self,
        headless: bool = False,
        slow_mo: int = 100,
        viewport: dict = None,
        user_data_dir: str = None,
    ):
        self.headless = headless
        self.slow_mo = slow_mo
        self.viewport = viewport or {"width": 1920, "height": 1080}
        self.user_data_dir = user_data_dir

        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    async def start(self, storage_state: str = None) -> Page:
        """启动浏览器并返回主page对象

        如果指定了user_data_dir，则使用持久化上下文。
        否则使用非持久化上下文。

        Args:
            storage_state: Playwright storage_state JSON 文件路径，
                          用于恢复之前的登录状态（Cookie/LocalStorage）。
        """
        self._playwright = await async_playwright().start()

        launch_options = {
            "headless": self.headless,
            "slow_mo": self.slow_mo,
        }

        context_options = {
            "viewport": self.viewport,
        }
        if storage_state and Path(storage_state).exists():
            context_options["storage_state"] = storage_state

        if self.user_data_dir:
            # 使用持久化上下文（保留Cookie/LocalStorage）
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=self.user_data_dir,
                **launch_options,
                **context_options,
            )
            self._browser = self._context.browser
            self._page = self._context.pages[0] if self._context.pages else await self._context.new_page()
        else:
            self._browser = await self._playwright.chromium.launch(**launch_options)
            self._context = await self._browser.new_context(**context_options)
            self._page = await self._context.new_page()

        # 设置默认超时
        self._page.set_default_timeout(30000)

        return self._page

    async def stop(self):
        """关闭浏览器并清理资源"""
        if self._context:
            await self._context.close()
            self._context = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None
        self._page = None

    async def new_page(self) -> Page:
        """在已有浏览器上下文中新建页面"""
        if not self._context:
            raise RuntimeError("Browser context not started. Call start() first.")
        return await self._context.new_page()

    async def save_session(self, path: str):
        """保存会话状态到文件

        包含Cookie、LocalStorage等，可用于下次恢复登录状态。
        """
        if not self._context:
            raise RuntimeError("Browser context not started.")
        session_path = Path(path)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        storage_state = await self._context.storage_state(path=str(session_path))
        return storage_state

    async def load_session(self, path: str):
        """从文件加载会话状态

        注意: 需要在start()之前调用，或者在新的上下文中使用。
        当前实现会在已有context上重新创建。
        """
        session_path = Path(path)
        if not session_path.exists():
            raise FileNotFoundError(f"Session file not found: {path}")

        # 关闭现有context
        if self._context:
            await self._context.close()

        self._context = await self._browser.new_context(
            viewport=self.viewport,
            storage_state=str(session_path),
        )
        self._page = await self._context.new_page()
        self._page.set_default_timeout(30000)
        return self._page

    async def take_screenshot(self, path: str = "screenshot.png") -> str:
        """截取当前页面的屏幕截图"""
        if not self._page:
            raise RuntimeError("Page not available.")
        screenshot_path = Path(path)
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        await self._page.screenshot(path=str(screenshot_path), full_page=True)
        return str(screenshot_path)

    def get_page(self) -> Page:
        """获取当前主page对象"""
        if not self._page:
            raise RuntimeError("Page not available. Call start() first.")
        return self._page

    @property
    def page(self) -> Optional[Page]:
        """当前page属性"""
        return self._page

    @property
    def context(self) -> Optional[BrowserContext]:
        """当前browser context属性"""
        return self._context

    @property
    def browser(self) -> Optional[Browser]:
        """当前browser实例属性"""
        return self._browser


class ZhihuBrowser:
    """知乎专用浏览器封装

    基于BrowserManager，提供知乎网站特定的导航和状态检测功能。
    """

    BASE_URL = "https://www.zhihu.com"
    WRITE_URL = "https://zhuanlan.zhihu.com/write"
    LOGIN_URL = "https://www.zhihu.com/signin"

    def __init__(self, browser_manager: BrowserManager):
        self.browser = browser_manager
        self._page: Optional[Page] = None

    async def _get_page(self) -> Page:
        """获取当前page，如果未启动则自动启动"""
        if self._page is None:
            self._page = self.browser.get_page()
        return self._page

    async def navigate_to_zhihu(self):
        """导航到知乎首页"""
        page = await self._get_page()
        await page.goto(self.BASE_URL, wait_until="networkidle")
        # 等待页面基本元素加载
        await page.wait_for_load_state("domcontentloaded")
        await asyncio.sleep(1)

    async def navigate_to_write(self):
        """导航到写文章页面"""
        page = await self._get_page()
        await page.goto(self.WRITE_URL, wait_until="networkidle")
        # 等待编辑器加载
        try:
            await page.wait_for_selector("textarea[placeholder*=\"标题\"], .WriteIndex-titleInput textarea, .DraftEditor-root", timeout=15000)
        except Exception:
            pass  # 即使超时也继续

    async def navigate_to_login(self):
        """导航到登录页面"""
        page = await self._get_page()
        await page.goto(self.LOGIN_URL, wait_until="networkidle")
        await asyncio.sleep(1)

    async def is_logged_in(self) -> bool:
        """检查是否已登录知乎

        通过检测页面上是否存在用户头像、'我的' 链接或登录状态Cookie来判断。
        """
        try:
            page = await self._get_page()
            # 方法1: 检测登录用户头像元素
            avatar_selectors = [
                "img[alt*=\"头像\"]",
                ".AppHeader-profile img",
                "[class*='Avatar']",
                "a[href*='people'] img",
            ]
            for selector in avatar_selectors:
                try:
                    element = await page.query_selector(selector)
                    if element and await element.is_visible():
                        return True
                except Exception:
                    continue

            # 方法2: 检测'我的' 或 '创作中心' 等登录后特有元素
            logged_in_selectors = [
                "text=创作中心",
                "text=我的",
                "a[href*='creator']",
                "[class*='Creator']",
            ]
            for selector in logged_in_selectors:
                try:
                    element = await page.query_selector(selector)
                    if element and await element.is_visible():
                        return True
                except Exception:
                    continue

            # 方法3: 检查Cookie中的登录状态
            cookies = await page.context.cookies()
            for cookie in cookies:
                if cookie.get("name") in ("z_c0", "d_c0", "_zap"):
                    return True

            return False
        except Exception:
            return False

    async def get_current_user(self) -> str:
        """获取当前登录用户名

        通过检测用户菜单中的名称来识别。
        """
        try:
            page = await self._get_page()
            # 尝试获取用户名
            name_selectors = [
                "[class*='AppHeader-profile'] [class*='name']",
                "[class*='UserName']",
                "img[alt]",
            ]
            for selector in name_selectors:
                try:
                    element = await page.query_selector(selector)
                    if element:
                        text = await element.get_attribute("alt") or await element.inner_text()
                        if text and text.strip():
                            return text.strip()
                except Exception:
                    continue
            return ""
        except Exception:
            return ""

    async def wait_for_qr_scan(self, timeout: int = 120) -> bool:
        """等待用户扫码登录

        循环检测登录状态，直到超时。
        返回: 是否登录成功
        """
        page = await self._get_page()
        start_time = time.time()
        check_interval = 2

        print(f"[*] 等待扫码登录... (超时: {timeout}秒)")
        while time.time() - start_time < timeout:
            is_login = await self.is_logged_in()
            if is_login:
                user = await self.get_current_user()
                print(f"[+] 登录成功! 用户: {user or '未知'}")
                return True
            await asyncio.sleep(check_interval)

        print("[-] 扫码登录超时")
        return False

    async def wait_for_element(
        self,
        selector: str,
        timeout: int = 10,
        state: str = "visible",
    ):
        """等待元素出现

        封装Playwright的wait_for_selector，提供更友好的接口。
        """
        page = await self._get_page()
        return await page.wait_for_selector(selector, timeout=timeout * 1000, state=state)

    async def safe_click(self, selector: str, timeout: int = 10) -> bool:
        """安全点击元素

        先等待元素可见，然后点击。
        返回: 是否点击成功
        """
        try:
            page = await self._get_page()
            element = await page.wait_for_selector(selector, timeout=timeout * 1000)
            if element:
                await element.click()
                return True
            return False
        except Exception:
            return False

    async def safe_input(self, selector: str, text: str, timeout: int = 10) -> bool:
        """安全输入文本

        先清空已有内容，再输入新内容。
        返回: 是否输入成功
        """
        try:
            page = await self._get_page()
            element = await page.wait_for_selector(selector, timeout=timeout * 1000)
            if element:
                await element.fill("")
                await element.fill(text)
                return True
            return False
        except Exception:
            return False

    async def scroll_to_bottom(self):
        """滚动到页面底部"""
        page = await self._get_page()
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(0.5)

    async def scroll_to_element(self, selector: str):
        """滚动到指定元素"""
        page = await self._get_page()
        element = await page.query_selector(selector)
        if element:
            await element.scroll_into_view_if_needed()
            await asyncio.sleep(0.5)
