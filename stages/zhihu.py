"""知乎Stage - 通过统一的BrowserExecutor执行所有操作

所有操作都通过 ``ActionExecutor.execute()`` 执行，符合统一框架设计。
支持 Playbook 自动记录、Metrics 自动追踪、Recovery 自动触发。

支持的公开操作:
    - ``login``: 扫码登录并保存 session
    - ``write_article``: 写文章（标题 + 正文 + 可选配图）
    - ``publish_article``: 发布文章
    - ``search_article``: 搜索文章并返回 URL
    - ``comment_article``: 评论文章
    - ``like_article``: 点赞/赞同文章
    - ``collect_article``: 收藏文章
    - ``thank_article``: 喜欢/感谢文章
    - ``full_task_write_and_publish``: 端到端: 生成 → 配图 → 发布
    - ``full_task_search_and_interact``: 端到端: 搜索 → 评论 → 点赞 → 收藏 → 喜欢

Usage::

    executor = BrowserExecutor(headless=False)
    await executor.setup()

    stage = ZhihuStage(executor=executor)
    success = await stage.login()
    article = await stage.write_article("标题", "正文")
    url = await stage.publish_article(article)

    await executor.teardown()
"""

import asyncio
import json
import os
import random
import string
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.executor import BrowserExecutor, Context, ExecutionResult
from core.task_analyzer import Step
from core.metrics import MetricsTracker
from core.playbook import PlaybookManager


@dataclass
class Article:
    """文章数据结构。

    Attributes:
        title: 文章标题。
        content: 文章正文（Markdown 格式）。
        image_path: 配图路径（空字符串表示无配图）。
        url: 发布后的文章 URL（空字符串表示未发布）。
        published: 是否已发布。
    """

    title: str
    content: str
    image_path: str = ""
    url: str = ""
    published: bool = False


@dataclass
class InteractionResult:
    """交互操作结果。

    Attributes:
        success: 整体是否成功。
        actions: 成功执行的操作列表（如 ``["search", "like", "collect"]``）。
        article_url: 操作目标文章 URL。
        errors: 错误信息列表。
    """

    success: bool = False
    actions: List[str] = field(default_factory=list)
    article_url: str = ""
    errors: List[str] = field(default_factory=list)


class ZhihuStage:
    """知乎 Stage - 统一框架实现。

    所有操作通过 ``BrowserExecutor.execute()`` 执行，支持：

    - 操作手册（Playbook）自动记录
    - Metrics 自动追踪
    - 步骤级别的 Recovery 自动触发

    Args:
        executor: ``BrowserExecutor`` 实例（统一执行器）。
        llm_client: LLM 客户端（文章生成，可选）。
        image_generator: 图片生成器（配图生成，可选）。
        playbook_manager: ``PlaybookManager`` 实例（操作手册管理，可选）。
        metrics_tracker: ``MetricsTracker`` 实例（指标追踪，可选）。

    Attributes:
        BASE_URL: 知乎首页地址。
        WRITE_URL: 写文章页面地址。
        LOGIN_URL: 登录页面地址。
        SEARCH_URL: 搜索页面地址模板。
    """

    BASE_URL = "https://www.zhihu.com"
    WRITE_URL = "https://zhuanlan.zhihu.com/write"
    LOGIN_URL = "https://www.zhihu.com/signin"
    SEARCH_URL = "https://www.zhihu.com/search?type=content&q={keyword}"

    def __init__(
        self,
        executor: BrowserExecutor,
        llm_client: Any = None,
        image_generator: Any = None,
        playbook_manager: Optional[PlaybookManager] = None,
        metrics_tracker: Optional[MetricsTracker] = None,
        session_file: str = "",
    ) -> None:
        self.executor = executor
        self.llm = llm_client
        self.image_gen = image_generator
        self.playbook = playbook_manager
        self.metrics = metrics_tracker
        # session 文件路径（与 BrowserExecutor 保持一致）
        self.session_file = session_file or "playbooks/zhihu/session.json"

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
            context: 执行上下文，默认使用 ``executor.page`` 构造。

        Returns:
            ``ExecutionResult`` 实例。
        """
        if context is None:
            context = Context(page=self.executor.page)

        # 记录步骤（用于 Playbook）
        self._current_steps.append(step)

        # 执行（BrowserExecutor 内部自动追踪 Metrics）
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

    async def _navigate(self, url: str, timeout: int = 15) -> ExecutionResult:
        """导航到指定 URL。

        Args:
            url: 目标 URL。
            timeout: 导航超时（秒），默认 15。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="navigate",
            target=f"Navigate to {url}",
            selector=url,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _click(
        self,
        selector: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """点击元素。

        Args:
            selector: CSS 选择器。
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

    async def _input(
        self,
        selector: str,
        value: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """输入文本。

        Args:
            selector: 输入框 CSS 选择器。
            value: 要输入的文本。
            target_desc: 目标自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="input",
            target=target_desc or selector,
            selector=selector,
            value=value,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _wait(
        self,
        selector: str = "",
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """等待元素或条件。

        Args:
            selector: CSS 选择器（留空时按固定时间等待）。
            target_desc: 等待目标的自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="wait",
            target=target_desc or selector,
            selector=selector,
            timeout=timeout,
        )
        return await self._execute(step)

    async def _scroll(
        self,
        direction: str = "down",
        target_desc: str = "",
        amount: int = 500,
    ) -> ExecutionResult:
        """滚动页面。

        Args:
            direction: 滚动方向（``"down"`` | ``"up"`` | ``"left"`` | ``"right"``）。
            target_desc: 目标自然语言描述。
            amount: 滚动距离（像素），默认 500。

        Returns:
            ``ExecutionResult``。
        """
        desc = f"Scroll {direction} {amount}px"
        step = Step(
            action="scroll",
            target=target_desc or desc,
            selector=direction,
        )
        return await self._execute(step)

    async def _hotkey(self, keys: str) -> ExecutionResult:
        """发送快捷键。

        Args:
            keys: 键名组合，如 ``"ctrl+a"``、``"enter"``。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="hotkey",
            target=f"Hotkey {keys}",
            selector=keys,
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

    async def _upload(
        self,
        selector: str,
        file_path: str,
        target_desc: str = "",
        timeout: int = 10,
    ) -> ExecutionResult:
        """上传文件。

        Args:
            selector: 文件输入框 CSS 选择器。
            file_path: 要上传的文件路径。
            target_desc: 目标自然语言描述。
            timeout: 超时（秒），默认 10。

        Returns:
            ``ExecutionResult``。
        """
        step = Step(
            action="upload",
            target=target_desc or f"Upload {file_path}",
            selector=selector,
            value=file_path,
            timeout=timeout,
        )
        return await self._execute(step)

    # ═══════════════════════════════════════════════════
    # 核心业务方法
    # ═══════════════════════════════════════════════════

    async def login(
        self,
        username: str = "",
        password: str = "",
        session_file: str = "",
    ) -> bool:
        """登录知乎。

        流程：

        1. 优先检查当前是否已登录（BrowserExecutor 可能已通过 storage_state 自动恢复）。
        2. 如果未登录，检查 session 文件并尝试恢复。
        3. 如果 session 恢复失败，走扫码登录流程。
        4. 登录成功后保存 session。

        如果提供了 ``username`` 和 ``password``，会先尝试密码登录，
        失败后再回退到扫码。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            username: 用户名（预留，暂不支持自动输入）。
            password: 密码（预留，暂不支持自动输入）。
            session_file: session 保存路径（默认使用 ``self.session_file``）。

        Returns:
            是否登录成功。
        """
        self._current_task = "知乎登录"
        self._current_steps = []

        print(f"[*] Task: {self._current_task}")

        # 使用实例配置的 session_file（与 BrowserExecutor 保持一致）
        sf = session_file or self.session_file
        session_path = Path(sf)
        print(f"  [*] Session file path: {session_path.resolve()}")

        # ━━ Step 0: 检查当前页面是否已登录 ━━
        # BrowserExecutor 可能已通过 storage_state 自动恢复登录态
        print(f"  [Step 0/4] 检查当前登录状态...")
        try:
            current_url = await self._get_current_url()
            print(f"      当前URL: {current_url[:60] if current_url else 'empty'}...")
            # 无论当前在什么页面，直接检测登录标志
            already_logged_in = await self._is_logged_in()
            if already_logged_in:
                print("  [+] Already logged in (storage_state auto-restored)")
                await self._record_playbook("zhihu", self._current_task, self._current_steps, True)
                return True
        except Exception as e:
            print(f"      登录状态检查异常: {e}")

        # ━━ Step 1: Session 文件恢复尝试 ━━
        if session_path.exists():
            print(f"  [*] Found session file: {session_path.resolve()}")
            # 导航到首页检测登录状态
            result = await self._navigate(self.BASE_URL, timeout=15)
            if result.success:
                await asyncio.sleep(2)
                login_check = await self._is_logged_in()
                if login_check:
                    print("  [+] Session restored from file, already logged in")
                    await self._record_playbook("zhihu", self._current_task, self._current_steps, True)
                    return True
                else:
                    print("  [*] Session file exists but expired, need re-login")
            # 未登录，继续下面的登录流程
        else:
            print(f"  [*] No session file found at: {session_path.resolve()}")

        # 步骤 1: 导航到登录页
        print("  [Step 1/4] 打开登录页面...")
        result = await self._navigate(self.LOGIN_URL, timeout=20)
        if not result.success:
            print(f"  [-] Failed: {result.message}")
            await self._record_playbook("zhihu", self._current_task, self._current_steps, False)
            return False
        await asyncio.sleep(2)

        # 如果提供了用户名密码，尝试密码登录
        if username and password:
            print("  [*] Trying password login...")
            pw_success = await self._try_password_login(username, password)
            if pw_success:
                print("  [+] Password login success")
                await self._save_session(session_file)
                await self._record_playbook("zhihu", self._current_task, self._current_steps, True)
                return True
            print("  [*] Password login failed, fallback to QR code")
            await self._navigate(self.LOGIN_URL, timeout=20)
            await asyncio.sleep(2)

        # 步骤 2: 等待二维码出现
        print("  [Step 2/4] 等待二维码加载...")
        qr_selectors = [
            "img[class*='qr']",
            "[class*='QrCode']",
            "canvas",
        ]
        qr_found = False
        for sel in qr_selectors:
            result = await self._wait(sel, target_desc="QR code", timeout=3)
            if result.success:
                qr_found = True
                break
        if not qr_found:
            print("  [!] QR code not detected, please scan if visible")

        # 步骤 3: 等待扫码登录（循环检测）
        print("  [Step 3/4] 等待扫码登录（120 秒超时）...")
        login_success = await self._wait_for_login(timeout=120)
        if not login_success:
            print("  [-] 登录超时")
            await self._record_playbook("zhihu", self._current_task, self._current_steps, False)
            return False
        print("  [+] 登录成功")

        # 步骤 4: 保存 session
        print("  [Step 4/4] 保存登录状态...")
        await self._save_session(sf)

        # 记录 Playbook
        await self._record_playbook("zhihu", self._current_task, self._current_steps, True)

        return True

    async def write_article(
        self,
        title: str,
        content: str,
        generate_image: bool = True,
    ) -> Article:
        """写文章。

        流程：

        1. 导航到写文章页面。
        2. 等待编辑器加载。
        3. 输入标题。
        4. 输入正文。
        5. 生成并插入配图（可选）。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            title: 文章标题。
            content: 文章正文（支持 Markdown 格式）。
            generate_image: 是否自动生成配图，默认 ``True``。

        Returns:
            ``Article`` 对象。

        Raises:
            RuntimeError: 当无法打开写文章页面时抛出。
        """
        self._current_task = "知乎写文章"
        self._current_steps = []

        article = Article(title=title, content=content)

        print(f"[*] Task: {self._current_task} - '{title}'")

        # 步骤 1: 导航到写文章页面
        print("  [Step 1/5] 打开写文章页面...")
        result = await self._navigate(self.WRITE_URL, timeout=20)
        if not result.success:
            raise RuntimeError(f"无法打开写文章页面: {result.message}")
        await asyncio.sleep(3)

        # 步骤 2: 等待编辑器加载
        print("  [Step 2/5] 等待编辑器加载...")
        editor_found = await self._wait_for_editor(timeout=15)
        if not editor_found:
            print("  [!] Editor not fully loaded, will try anyway")
        await asyncio.sleep(2)

        # 步骤 3: 输入标题
        print(f"  [Step 3/5] 输入标题: {title[:50]}...")
        title_input_success = await self._input_title(title)
        if not title_input_success:
            print("  [-] 标题输入失败")

        # 步骤 4: 输入正文
        if content:
            print(f"  [Step 4/5] 输入正文 ({len(content)} 字符)...")
            content_input_success = await self._input_content(content)
            if not content_input_success:
                print("  [-] 正文输入失败")

        # 步骤 5: 生成配图
        if generate_image and self.image_gen:
            print("  [Step 5/5] 生成配图...")
            try:
                image_path = await self._generate_cover_image(title)
                article.image_path = image_path
                await self._insert_image_to_editor(image_path)
            except Exception as e:
                print(f"  [-] 配图生成失败: {e}")

        # 记录 Playbook
        await self._record_playbook("zhihu", f"知乎写文章-{title[:20]}", self._current_steps, True)

        return article

    async def publish_article(self, article: Optional[Article] = None) -> str:
        """发布文章。

        知乎写文章页面发布按钮在**顶部工具栏右侧**。
        点击后会弹出确认框，需要二次确认。

        流程：
        1. 关闭可能的弹窗。
        2. 点击顶部"发布"按钮。
        3. 在确认弹窗中点击"确认发布"。
        4. 等待发布完成，获取文章URL。

        Args:
            article: 要发布的 Article 对象（可选）。

        Returns:
            文章 URL。
        """
        self._current_task = "知乎发布文章"
        self._current_steps = []
        print(f"[*] Task: {self._current_task}")

        # 步骤0: 关闭可能的弹窗/遮罩
        await self._close_modal_if_present()
        await asyncio.sleep(1)

        # 步骤1: 点击顶部"发布"按钮
        print("  [Step 1/3] 点击发布按钮...")

        # 知乎写文章页面的发布按钮通常在顶部工具栏右侧
        # 使用精确选择器避免点到文章正文中含"发布"文字的元素
        publish_sels = [
            # 精确匹配：顶部工具栏的发布按钮
            "[class*='WriteIndex'] [class*='Publish']",
            "[class*='WriteIndex'] button[class*='publish']",
            # 通过 aria-label
            'button[aria-label="发布"]',
            # 通过data-testid或其他属性
            "[data-testid*='publish']",
        ]

        clicked = False
        page = self.executor.page

        for sel in publish_sels:
            result = await self._click(sel, target_desc="publish button", timeout=3)
            if result.success:
                clicked = True
                break

        if not clicked:
            # 最后手段：JavaScript强制点击发布按钮
            try:
                clicked = await page.evaluate("""() => {
                    // 1. 关闭所有modal
                    document.querySelectorAll('[class*="Modal-backdrop"]').forEach(el => el.remove());
                    // 2. 在工具栏区域找发布按钮
                    const toolbar = document.querySelector('[class*="WriteIndex"], [class*="toolbar"]');
                    if (toolbar) {
                        const btn = toolbar.querySelector('button');
                        if (btn && (btn.textContent.includes('发布') || btn.getAttribute('aria-label')?.includes('发布'))) {
                            btn.click();
                            return true;
                        }
                    }
                    // 3. 全局找发布按钮（避开正文区域）
                    const btns = document.querySelectorAll('button');
                    for (const btn of btns) {
                        const text = btn.textContent.trim();
                        const aria = btn.getAttribute('aria-label') || '';
                        if ((text === '发布' || aria === '发布') && btn.offsetHeight > 0) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                }""")
                if clicked:
                    print("  [+] JS clicked publish button")
                    await asyncio.sleep(1)
            except Exception as e:
                print(f"  [-] JS click failed: {e}")

        if not clicked:
            raise RuntimeError("找不到发布按钮")

        await asyncio.sleep(2)

        # 步骤2: 在确认面板中再次点击"发布"
        print("  [Step 2/3] 确认发布...")
        # 根据测试日志，[class*='PublishPanel'] button:has-text('发布') 可以成功
        confirm_sels = [
            "[class*='PublishPanel'] button:has-text('发布')",
            "[class*='PublishPanel'] button[type='submit']",
            "button:has-text('确认发布')",
            "button:has-text('确定')",
        ]
        for sel in confirm_sels:
            result = await self._click(sel, target_desc="confirm publish", timeout=5)
            if result.success:
                print(f"  [+] 已确认发布")
                break
        else:
            print("  [!] 未找到确认按钮，可能已自动发布")

        await asyncio.sleep(3)

        # 步骤3: 获取文章URL
        print("  [Step 3/3] 获取文章URL...")
        url = await self._get_current_url()

        if article:
            article.url = url
            article.published = bool(url)

        await self._record_playbook("zhihu", self._current_task, self._current_steps, True)

        if url:
            print(f"  [+] 发布成功: {url}")
        else:
            print("  [!] 未获取到URL，请检查是否发布成功")
        return url

    async def search_article(
        self,
        keyword: str,
        author: str = "",
    ) -> str:
        """搜索文章。

        流程：

        1. 导航到搜索页。
        2. 筛选"文章"类型。
        3. 点击第一个匹配结果。
        4. 返回 URL。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            keyword: 搜索关键词。
            author: 作者名（可选筛选）。

        Returns:
            文章 URL（空字符串表示未找到）。
        """
        self._current_task = "知乎搜索文章"
        self._current_steps = []

        print(f"[*] Task: {self._current_task} - '{keyword}'")

        # 导航到搜索页
        search_url = self.SEARCH_URL.format(keyword=keyword.replace(" ", "+"))
        result = await self._navigate(search_url, timeout=20)
        if not result.success:
            print(f"  [-] 搜索页面打开失败: {result.message}")
            await self._record_playbook("zhihu", f"知乎搜索-{keyword}", self._current_steps, False)
            return ""
        await asyncio.sleep(3)

        # 筛选"文章"类型
        article_tab_selectors = [
            "text=文章",
            "a:has-text('文章')",
            "[class*='SearchTabs'] :text('文章')",
        ]
        for sel in article_tab_selectors:
            result = await self._click(sel, target_desc="article tab", timeout=3)
            if result.success:
                await asyncio.sleep(2)
                break

        # 点击第一个搜索结果
        article_selectors = [
            "[class*='SearchResult'] h2 a",
            "[class*='ContentItem'] h2 a",
            "a[data-za-detail-view-id]",
            ".SearchResult-Card a",
            "h2.ContentItem-title a",
            "a[href*='/p/']",
        ]
        article_clicked = False
        for sel in article_selectors:
            result = await self._click(sel, target_desc="first search result", timeout=5)
            if result.success:
                article_clicked = True
                break
        if not article_clicked:
            print("  [-] 未找到搜索结果")
            await self._record_playbook("zhihu", f"知乎搜索-{keyword}", self._current_steps, False)
            return ""

        await asyncio.sleep(2)
        url = await self._get_current_url()

        # 记录 Playbook
        await self._record_playbook("zhihu", f"知乎搜索-{keyword}", self._current_steps, True)

        print(f"  [+] 找到文章: {url}")
        return url

    async def comment_article(self, article_url: str, comment: str) -> bool:
        """评论文章。

        流程：

        1. 打开文章页面。
        2. 滚动到评论区。
        3. 点击评论输入框。
        4. 输入评论内容。
        5. 点击发表评论。

        所有操作通过 ``_execute()`` 走统一入口。

        Args:
            article_url: 文章 URL。
            comment: 评论内容。

        Returns:
            是否成功。
        """
        self._current_task = "知乎评论文章"
        self._current_steps = []

        # 打开文章
        result = await self._navigate(article_url, timeout=15)
        if not result.success:
            return False
        await asyncio.sleep(2)

        # 滚动到评论区
        await self._scroll("down", target_desc="scroll to comment section", amount=1000)
        await asyncio.sleep(1)

        # 点击评论输入框
        input_selectors = [
            "textarea[placeholder*='评论']",
            "[contenteditable='true']",
            "[class*='CommentEditor']",
            "text=写下你的评论",
        ]
        comment_clicked = False
        for sel in input_selectors:
            result = await self._click(sel, target_desc="comment input box", timeout=5)
            if result.success:
                comment_clicked = True
                break
        if not comment_clicked:
            print("  [-] Comment input not found")
            return False
        await asyncio.sleep(1)

        # 输入评论
        comment_input = False
        for sel in input_selectors:
            result = await self._input(sel, comment, target_desc="comment box", timeout=5)
            if result.success:
                comment_input = True
                break
        if not comment_input:
            # 备选：使用键盘输入
            try:
                await self.executor.page.keyboard.type(comment, delay=10)
                comment_input = True
            except Exception as e:
                print(f"  [-] Failed to input comment: {e}")
                return False
        await asyncio.sleep(1)

        # 点击发表评论
        submit_selectors = [
            "button:has-text('发布')",
            "button:has-text('发送')",
            "button:has-text('评论')",
            "[class*='Submit']",
        ]
        for sel in submit_selectors:
            result = await self._click(sel, target_desc="submit comment", timeout=5)
            if result.success:
                print("  [+] Comment posted")
                await self._record_playbook("zhihu", "知乎评论文章", self._current_steps, True)
                return True

        return False

    async def like_article(self, article_url: str) -> bool:
        """点赞文章（点击赞同按钮）。

        Args:
            article_url: 文章 URL。

        Returns:
            是否成功。
        """
        return await self._interact_with_article(article_url, "赞同", "知乎点赞")

    async def collect_article(
        self,
        article_url: str,
        collection_name: str = "",
    ) -> bool:
        """收藏文章。

        Args:
            article_url: 文章 URL。
            collection_name: 收藏夹名称（可选，默认使用第一个收藏夹）。

        Returns:
            是否成功。
        """
        self._current_task = "知乎收藏文章"
        self._current_steps = []

        result = await self._navigate(article_url, timeout=15)
        if not result.success:
            return False
        await asyncio.sleep(2)

        # 点击收藏按钮
        collect_selectors = [
            "button:has-text('收藏')",
            "button:has-text('★')",
            "[class*='FavoriteButton']",
        ]
        collect_clicked = False
        for sel in collect_selectors:
            result = await self._click(sel, target_desc="collect button", timeout=5)
            if result.success:
                collect_clicked = True
                break
        if not collect_clicked:
            return False
        await asyncio.sleep(2)

        # 选择收藏夹
        if collection_name:
            folder_sel = f"text={collection_name}"
            result = await self._click(folder_sel, target_desc="select collection folder", timeout=5)
            if result.success:
                await asyncio.sleep(1)

        # 确认收藏
        confirm_selectors = [
            "button:has-text('确定')",
            "button:has-text('收藏')",
            "button:has-text('确认')",
        ]
        for sel in confirm_selectors:
            result = await self._click(sel, target_desc="confirm collect", timeout=3)
            if result.success:
                print("  [+] Article collected")
                await self._record_playbook("zhihu", "知乎收藏文章", self._current_steps, True)
                return True

        # 可能已经收藏成功（弹窗无确认按钮直接关闭的情况）
        await self._record_playbook("zhihu", "知乎收藏文章", self._current_steps, True)
        return True

    async def thank_article(self, article_url: str) -> bool:
        """喜欢文章（点击喜欢/感谢按钮）。

        Args:
            article_url: 文章 URL。

        Returns:
            是否成功。
        """
        return await self._interact_with_article(article_url, "喜欢", "知乎喜欢")

    # ═══════════════════════════════════════════════════
    # 端到端复合任务
    # ═══════════════════════════════════════════════════

    async def full_task_write_and_publish(
        self,
        title: str = "",
        topic: str = "",
    ) -> Dict[str, Any]:
        """完整任务：自动生成文章内容 → 配图 → 发布。

        如果 ``title`` 和正文都提供，直接使用；
        如果只提供 ``topic``，使用 LLM 自动生成文章。

        Args:
            title: 文章标题。
            topic: 文章主题（用于 LLM 生成）。

        Returns:
            包含 ``article_url``、``article``、``metrics`` 的字典。
        """
        start_time = time.time()
        metrics: Dict[str, Any] = {
            "duration_total": 0.0,
            "llm_tokens_input": 0,
            "llm_tokens_output": 0,
            "steps_total": 0,
            "steps_success": 0,
            "retries": 0,
            "success": False,
        }

        try:
            # 步骤 1: 登录
            print("=" * 50)
            print("Step 1: Login")
            print("=" * 50)
            login_success = await self.login()
            metrics["steps_total"] += 1
            if login_success:
                metrics["steps_success"] += 1
            else:
                print("[-] Login failed, cannot continue")
                return {"article_url": "", "metrics": metrics}

            # 步骤 2: 生成文章内容（如果需要）
            content = ""
            if topic and self.llm:
                print("\n" + "=" * 50)
                print("Step 2: Generate article content")
                print("=" * 50)
                title, content = await self._generate_article_content(topic)
                metrics["steps_total"] += 1
                metrics["steps_success"] += 1
            elif title and topic:
                content = topic  # 直接使用提供的 content
            elif not title:
                raise ValueError("Either title or topic must be provided")

            if not content:
                content = f"关于{title}的详细内容。"

            # 步骤 3: 写文章
            print("\n" + "=" * 50)
            print("Step 3: Write article")
            print("=" * 50)
            article = await self.write_article(
                title=title, content=content, generate_image=True
            )
            metrics["steps_total"] += 1
            metrics["steps_success"] += 1

            # 步骤 4: 发布
            print("\n" + "=" * 50)
            print("Step 4: Publish article")
            print("=" * 50)
            article_url = await self.publish_article(article)
            metrics["steps_total"] += 1
            if article_url:
                metrics["steps_success"] += 1
                metrics["success"] = True

            metrics["duration_total"] = round(time.time() - start_time, 2)

            return {
                "article_url": article_url,
                "article": article,
                "metrics": metrics,
            }

        except Exception as e:
            metrics["duration_total"] = round(time.time() - start_time, 2)
            print(f"[-] Task failed: {e}")
            traceback.print_exc()
            return {"article_url": "", "metrics": metrics, "error": str(e)}

    async def full_task_search_and_interact(
        self,
        article_title: str,
        comment: str = "",
    ) -> Dict[str, Any]:
        """完整任务：搜索文章 → 评论 → 点赞 → 收藏 → 喜欢。

        Args:
            article_title: 要搜索的文章标题。
            comment: 评论内容（可选）。

        Returns:
            ``InteractionResult`` 的字典表示。
        """
        result = InteractionResult()

        try:
            # 步骤 1: 登录
            login_success = await self.login()
            if not login_success:
                result.errors.append("Login failed")
                return result.__dict__

            # 步骤 2: 搜索文章
            print(f"[*] Searching for article: {article_title}")
            article_url = await self.search_article(article_title)
            result.article_url = article_url

            if not article_url:
                result.errors.append("Article not found")
                return result.__dict__

            print(f"[+] Found article: {article_url}")
            result.actions.append("search")

            # 步骤 3: 评论
            if comment:
                try:
                    success = await self.comment_article(article_url, comment)
                    if success:
                        result.actions.append("comment")
                        print("[+] Commented successfully")
                except Exception as e:
                    result.errors.append(f"Comment failed: {e}")

            # 步骤 4: 点赞
            try:
                success = await self.like_article(article_url)
                if success:
                    result.actions.append("like")
                    print("[+] Liked successfully")
            except Exception as e:
                result.errors.append(f"Like failed: {e}")

            # 步骤 5: 收藏
            try:
                success = await self.collect_article(article_url)
                if success:
                    result.actions.append("collect")
                    print("[+] Collected successfully")
            except Exception as e:
                result.errors.append(f"Collect failed: {e}")

            # 步骤 6: 喜欢
            try:
                success = await self.thank_article(article_url)
                if success:
                    result.actions.append("thank")
                    print("[+] Thanked successfully")
            except Exception as e:
                result.errors.append(f"Thank failed: {e}")

            result.success = len(result.actions) > 1  # 至少搜索 + 一个操作

        except Exception as e:
            result.errors.append(str(e))
            traceback.print_exc()

        return result.__dict__

    # ═══════════════════════════════════════════════════
    # 内部辅助方法
    # ═══════════════════════════════════════════════════

    async def _interact_with_article(
        self,
        url: str,
        button_text: str,
        task_name: str,
    ) -> bool:
        """通用文章互动方法。

        导航到文章页面后，尝试点击包含指定文本的按钮。

        Args:
            url: 文章 URL。
            button_text: 按钮上的文本（如 ``"赞同"``、``"喜欢"``）。
            task_name: 任务名称（用于 Playbook 记录）。

        Returns:
            是否成功。
        """
        self._current_task = task_name
        self._current_steps = []

        result = await self._navigate(url, timeout=15)
        if not result.success:
            return False
        await asyncio.sleep(2)

        # 点击按钮（多个候选选择器）
        selectors = [
            f"button:has-text('{button_text}')",
            f"[class*='{button_text}']",
        ]
        # 对"赞同"额外添加投票按钮选择器
        if button_text == "赞同":
            selectors.extend([
                "[class*='VoteButton']",
                "button:has-text('▲')",
            ])
        # 对"喜欢"额外添加感谢按钮选择器
        if button_text == "喜欢":
            selectors.extend([
                "[class*='ThankButton']",
                "button:has-text('♥')",
                "button:has-text('♡')",
                "button:has-text('感谢')",
            ])

        for sel in selectors:
            result = await self._click(sel, target_desc=f"{button_text} button", timeout=5)
            if result.success:
                print(f"  [+] {task_name} success")
                await self._record_playbook("zhihu", task_name, self._current_steps, True)
                return True

        print(f"  [-] {task_name} failed: button not found")
        return False

    async def _is_logged_in(self) -> bool:
        """检测当前是否已登录知乎。

        多策略检测：
        1. 先通过 URL 判断（登录后 URL 通常不是 signin 页面）。
        2. 检测页面上的头像/个人中心元素。
        3. 检测「创作中心」或「我的」等登录后特有的元素。

        Returns:
            是否已登录。
        """
        try:
            # 策略1: URL 检查
            if hasattr(self.executor, 'page') and self.executor.page:
                url = self.executor.page.url
                if url and "signin" not in url and "login" not in url:
                    # 如果在非登录页面检测到了登录标志，直接返回 True
                    pass  # 继续检查元素

            # 策略2: 登录标志元素检测
            check_selectors = [
                "img[alt*='头像']",
                ".AppHeader-profile img",
                ".AppHeader-profileEntry",
                "[class*='Avatar']",
                "a[href*='people'] img",
                "text=创作中心",
                "text=我的",
                "[class*='UserAvatar']",
                "button[aria-label*='个人中心']",
            ]
            for sel in check_selectors:
                try:
                    if hasattr(self.executor, 'page') and self.executor.page:
                        locator = self.executor.page.locator(sel).first
                        if await locator.count() > 0:
                            visible = await locator.is_visible(timeout=1500)
                            if visible:
                                return True
                except Exception:
                    continue

            # 策略3: 检测页面内容中是否包含登录后的特征文本
            try:
                if hasattr(self.executor, 'page') and self.executor.page:
                    content = await self.executor.page.content()
                    login_indicators = [
                        '"isLogin":true',
                        '"isLoggedIn":true',
                        'data-zop-username',
                        'class="AppHeader-profile"',
                    ]
                    for indicator in login_indicators:
                        if indicator in content:
                            return True
            except Exception:
                pass

        except Exception as e:
            print(f"      [!] _is_logged_in check error: {e}")

        return False

    async def _wait_for_login(self, timeout: int = 120) -> bool:
        """等待用户扫码登录（循环检测）。

        通过检测头像元素判断登录状态。

        Args:
            timeout: 最大等待时间（秒），默认 120。

        Returns:
            是否在超时前检测到登录成功。
        """
        start = time.perf_counter()
        while time.perf_counter() - start < timeout:
            if await self._is_logged_in():
                return True
            await asyncio.sleep(2)
        return False

    async def _wait_for_editor(self, timeout: int = 15) -> bool:
        """等待编辑器加载完成。

        检测标题输入框和正文编辑器的出现。

        Args:
            timeout: 超时时间（秒）。

        Returns:
            是否在超时前检测到编辑器。
        """
        editor_selectors = [
            "textarea[placeholder*='标题']",
            ".WriteIndex-titleInput textarea",
            "[contenteditable='true']",
            ".DraftEditor-root",
            "[class*='Editable-editor']",
        ]
        start = time.perf_counter()
        while time.perf_counter() - start < timeout:
            for sel in editor_selectors:
                result = await self._wait(sel, timeout=2)
                if result.success:
                    print(f"  [+] Editor loaded: {sel}")
                    return True
            await asyncio.sleep(1)
        print(f"  [*] Editor load timeout after {timeout}s, continuing anyway")
        return False

    async def _input_title(self, title: str) -> bool:
        """输入文章标题。

        尝试多个候选选择器定位标题输入框。

        Args:
            title: 文章标题。

        Returns:
            是否输入成功。
        """
        title_selectors = [
            "textarea[placeholder*='标题']",
            ".WriteIndex-titleInput textarea",
            "[class*='title'] textarea",
            "input[placeholder*='标题']",
        ]
        for sel in title_selectors:
            result = await self._input(sel, title, target_desc="title input", timeout=5)
            if result.success:
                await asyncio.sleep(0.5)
                return True
        return False

    async def _input_content(self, content: str) -> bool:
        """输入文章正文（处理富文本编辑器）。

        知乎编辑器使用 Draft.js，策略：点击编辑器区域后逐段输入。

        Args:
            content: 文章正文。

        Returns:
            是否输入成功。
        """
        # 定位正文编辑器
        editor_selectors = [
            "[contenteditable='true']",
            ".DraftEditor-root",
            "[class*='Editable'] [contenteditable]",
            ".WriteIndex-body [contenteditable]",
        ]

        editor_found = False
        for sel in editor_selectors:
            result = await self._click(sel, target_desc="content editor", timeout=5)
            if result.success:
                editor_found = True
                break

        if not editor_found:
            print("  [-] Content editor not found")
            return False

        await asyncio.sleep(0.5)

        # 分段输入内容
        paragraphs = content.split("\n")
        for i, para in enumerate(paragraphs):
            para = para.strip()
            if not para:
                continue

            # 逐段输入
            try:
                await self.executor.page.keyboard.type(para, delay=5)
            except Exception:
                # 备选：使用 JavaScript 设置
                try:
                    await self.executor.page.evaluate(
                        f"""
                        const editor = document.querySelector('[contenteditable=\"true\"]');
                        if (editor) {{
                            const p = document.createElement('p');
                            p.textContent = {json.dumps(para)};
                            editor.appendChild(p);
                        }}
                        """
                    )
                except Exception:
                    pass

            # 按回车换行（除了最后一段）
            if i < len(paragraphs) - 1:
                try:
                    await self.executor.page.keyboard.press("Enter")
                except Exception:
                    pass
                await asyncio.sleep(0.2)

        await asyncio.sleep(1)
        return True

    async def _try_password_login(self, username: str, password: str) -> bool:
        """尝试账号密码登录。

        知乎的登录流程可能包含验证码，稳定性不如扫码。

        Args:
            username: 用户名（手机号/邮箱）。
            password: 密码。

        Returns:
            是否登录成功。
        """
        try:
            # 切换到密码登录
            result = await self._click("text=密码登录", target_desc="password login tab", timeout=5)
            if not result.success:
                # 尝试查找密码登录链接
                await self._click("a:has-text('密码登录')", target_desc="password login link", timeout=3)
            await asyncio.sleep(1)

            # 输入用户名
            result = await self._input(
                "input[name='username']", username,
                target_desc="username input", timeout=5,
            )
            if not result.success:
                # 备选选择器
                await self._input(
                    "input[placeholder*='手机号']", username,
                    target_desc="phone input", timeout=3,
                )
            await asyncio.sleep(0.5)

            # 输入密码
            await self._input(
                "input[name='password']", password,
                target_desc="password input", timeout=5,
            )
            await asyncio.sleep(0.5)

            # 点击登录
            result = await self._click(
                "button[type='submit']",
                target_desc="login submit button", timeout=5,
            )
            await asyncio.sleep(5)

            # 检测是否登录成功
            return await self._wait_for_login(timeout=10)

        except Exception:
            return False

    async def _close_modal_if_present(self) -> bool:
        """关闭可能存在的弹窗/遮罩层。

        知乎在图片上传、发布等操作后会弹出 Modal，
        需要先关闭才能继续操作。

        Returns:
            是否检测并关闭了弹窗。
        """
        try:
            page = self.executor.page
            # 通过 JavaScript 关闭 Modal backdrop 和弹窗
            modal_closed = await page.evaluate("""
                () => {
                    let count = 0;
                    // 关闭 Modal backdrop
                    document.querySelectorAll(
                        '[class*="Modal-backdrop"], [class*="modal-backdrop"], 
                        [class*="Modal-overlay"], [class*="modal-overlay"]'
                    ).forEach(el => { el.click(); el.remove(); count++; });
                    // 关闭确认弹窗（点击"确认"或"知道了"）
                    const confirmTexts = ['确认', '知道了', '确定', '关闭', '取消'];
                    for (const text of confirmTexts) {
                        const btns = document.querySelectorAll('button, [role="button"]');
                        for (const btn of btns) {
                            if (btn.textContent.trim() === text && btn.offsetParent !== null) {
                                btn.click();
                                count++;
                            }
                        }
                    }
                    return count;
                }
            """)
            if modal_closed > 0:
                print(f"  [*] Closed {modal_closed} modal(s)")
                return True
            return False
        except Exception:
            return False

    async def _save_session(self, path: str) -> None:
        """保存浏览器 session。

        通过 Playwright 的 ``storage_state`` 保存 cookies 和 localStorage。

        Args:
            path: session 文件保存路径。
        """
        try:
            session_path = Path(path)
            session_path.parent.mkdir(parents=True, exist_ok=True)
            if self.executor.page and self.executor.page.context:
                await self.executor.page.context.storage_state(path=str(session_path))
                print(f"  [+] Session saved: {path}")
        except Exception as e:
            print(f"  [-] Session save failed: {e}")

    async def _generate_cover_image(self, title: str) -> str:
        """生成文章封面图。

        Args:
            title: 文章标题（用于生成配图 prompt）。

        Returns:
            图片文件路径（空字符串表示生成失败）。
        """
        if self.image_gen is None:
            return ""
        image_filename = f"cover_{int(time.time())}_{self._random_id()}.png"
        image_path = f"images/{image_filename}"
        Path("images").mkdir(parents=True, exist_ok=True)
        return await self.image_gen.generate_article_cover(title, output_path=image_path)

    async def _insert_image_to_editor(self, image_path: str) -> bool:
        """插入图片到知乎编辑器。

        实际测试发现：知乎编辑器上传图片后，图片会自动插入到编辑器中，
        不需要复杂的选择弹窗操作。

        流程：
        1. 点击编辑器获得焦点
        2. 点击上传图片按钮
        3. 上传文件
        4. 等待图片自动插入（知乎会自动处理）

        Args:
            image_path: 图片文件路径。

        Returns:
            是否插入成功。
        """
        abs_path = str(Path(image_path).resolve())
        if not Path(abs_path).exists():
            print(f"  [-] 图片不存在: {abs_path}")
            return False

        print(f"  [*] 插入图片: {Path(abs_path).name}")

        # 步骤1: 点击编辑器获得焦点
        await self._click("[contenteditable='true']", target_desc="编辑器焦点", timeout=5)

        # 步骤2: 点击上传图片按钮
        img_btn_sels = [
            'button[aria-label="图片"]',
            "[class*='ToolButton-picture']",
            "button:has-text('图片')",
        ]
        clicked = False
        for sel in img_btn_sels:
            result = await self._click(sel, target_desc="图片按钮", timeout=3)
            if result.success:
                clicked = True
                break
        if not clicked:
            print("  [-] 找不到图片按钮")
            return False
        await asyncio.sleep(1)

        # 步骤3: 上传文件
        file_sels = [
            'input[type="file"]',
            "input[accept*='image']",
        ]
        uploaded = False
        for sel in file_sels:
            result = await self._upload(sel, abs_path, target_desc="上传文件", timeout=10)
            if result.success:
                uploaded = True
                break
        if not uploaded:
            print("  [-] 文件上传失败")
            return False

        print(f"  [+] 文件已上传，等待图片插入...")

        # 步骤4: 等待图片自动插入编辑器（知乎自动处理，不需要手动选择）
        # 先等一段时间让上传完成
        await asyncio.sleep(5)

        # 检测图片是否已出现在编辑器中
        editor_img_sels = [
            "[contenteditable='true'] img",
            ".DraftEditor-root img",
            ".public-DraftEditor-content img",
        ]
        inserted = False
        for sel in editor_img_sels:
            try:
                result = await self._wait(sel, target_desc="编辑器中的图片", timeout=10)
                if result.success:
                    inserted = True
                    print("  [+] 图片已插入编辑器")
                    break
            except Exception:
                continue

        # 关闭可能存在的弹窗
        await self._close_modal_if_present()

        if inserted:
            return True
        else:
            # 图片可能已插入但检测不到，继续执行
            print("  [!] 图片状态不确定，继续执行")
            return True

    async def _get_current_url(self) -> str:
        """获取当前页面 URL。

        Returns:
            当前页面 URL（空字符串表示获取失败）。
        """
        try:
            return self.executor.page.url if self.executor.page else ""
        except Exception:
            return ""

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
            stage: 阶段标识，如 ``"zhihu"``。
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

    async def _generate_article_content(self, topic: str) -> Tuple[str, str]:
        """使用 LLM 生成文章内容。

        Args:
            topic: 文章主题。

        Returns:
            ``(title, content)`` 元组。
        """
        if self.llm is None:
            # 无 LLM 时使用默认内容
            title = f"关于{topic}的深度分析"
            content = (
                f"本文探讨了{topic}的相关内容。\n\n"
                f"{topic}是当前热门话题。\n\n"
                f"总结来说，{topic}值得我们深入思考。"
            )
            return title, content

        # 使用 LLM 生成
        prompt = f"""请为知乎写一篇关于"{topic}"的文章。

要求：
1. 标题吸引人，适合知乎风格
2. 正文结构清晰，有深度
3. 字数要求：正文部分 200-400 字即可（简洁精炼）
4. 使用Markdown格式
5. 包含1-2个小标题（## 二级标题）
6. 有简短引言和总结

请以如下格式输出：
标题：[文章标题]

正文：
[文章正文内容，200-400字]
"""

        try:
            response = await self.llm.chat(prompt)
            # 兼容多种返回格式
            if hasattr(response, "get"):
                text = response.get("content", "")
            elif hasattr(response, "content"):
                text = response.content
            else:
                text = str(response)

            # 记录 LLM Token 消耗到 Metrics
            if self.metrics and hasattr(response, "usage") and hasattr(response, "cost"):
                self.metrics.record_llm_usage(
                    response.usage.get("prompt_tokens", 0),
                    response.usage.get("completion_tokens", 0),
                    response.cost,
                )

            # 解析标题和正文
            title = ""
            content_lines: List[str] = []
            current_section: Optional[str] = None

            for line in text.split("\n"):
                if line.startswith("标题：") or line.startswith("标题:"):
                    sep = "：" if "：" in line else ":"
                    title = line.split(sep, 1)[1].strip()
                elif line.startswith("正文：") or line.startswith("正文:"):
                    current_section = "content"
                elif current_section == "content":
                    content_lines.append(line)
                elif title and not line.startswith("正文"):
                    content_lines.append(line)

            content = "\n".join(content_lines).strip()

            if not title:
                title = topic
            if not content:
                content = text

            return title.strip(), content.strip()

        except Exception as e:
            print(f"[-] LLM generation failed: {e}")
            title = f"关于{topic}的思考"
            content = f"本文探讨了{topic}的相关内容。\n\n{topic}是一个值得深入探讨的话题。"
            return title, content

    # ═══════════════════════════════════════════════════
    # 工具方法
    # ═══════════════════════════════════════════════════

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
