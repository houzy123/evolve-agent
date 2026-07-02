"""知乎Stage - 一阶段任务实现

支持的操作:
1. 登录知乎（扫码/账号密码）
2. 写文章（标题+正文）
3. 生成配图并插入
4. 发布文章
5. 搜索文章
6. 评论文章
7. 点赞、收藏、喜欢

依赖:
    - utils.browser: BrowserManager, ZhihuBrowser
    - utils.image: ImageGenerator
    - core.llm: LLMClient (可选，用于文章生成)
    - core.metrics: MetricsTracker (可选，用于性能追踪)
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
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class Article:
    """文章数据结构"""

    title: str
    content: str
    image_path: str = ""  # 配图路径
    url: str = ""  # 发布后的URL
    published: bool = False  # 是否已发布


@dataclass
class InteractionResult:
    """交互操作结果"""

    success: bool = False
    actions: List[str] = field(default_factory=list)
    article_url: str = ""
    errors: List[str] = field(default_factory=list)


class ZhihuStage:
    """知乎自动化Stage

    使用Playwright操作知乎网页版，支持:
    - 免登录（扫码登录一次后保存session）
    - 写文章并自动生成配图
    - 搜索文章
    - 评论、点赞、收藏

    Attributes:
        BASE_URL: 知乎首页地址
        WRITE_URL: 写文章页面地址
    """

    BASE_URL = "https://www.zhihu.com"
    WRITE_URL = "https://zhuanlan.zhihu.com/write"
    LOGIN_URL = "https://www.zhihu.com/signin"

    def __init__(
        self,
        browser_manager,
        image_generator=None,
        llm_client=None,
        metrics_tracker=None,
    ):
        """
        Args:
            browser_manager: BrowserManager实例
            image_generator: ImageGenerator实例（可选）
            llm_client: LLMClient实例（用于文章生成，可选）
            metrics_tracker: MetricsTracker实例（可选）
        """
        self.browser = browser_manager
        self.image_gen = image_generator
        self.llm = llm_client
        self.metrics = metrics_tracker
        self._zhihu_browser = None  # lazy init
        self._page: Optional[Any] = None

    def _get_zhihu_browser(self):
        """获取ZhihuBrowser实例（懒加载）"""
        if self._zhihu_browser is None:
            from utils.browser import ZhihuBrowser

            self._zhihu_browser = ZhihuBrowser(self.browser)
        return self._zhihu_browser

    async def _get_page(self):
        """获取当前page对象"""
        if self._page is None:
            self._page = self.browser.get_page()
        return self._page

    async def _ensure_browser(self):
        """确保浏览器已启动"""
        if self.browser.page is None:
            await self.browser.start()
            self._page = self.browser.page

    async def _safe_execute(
        self,
        action: Callable,
        *args,
        max_retries: int = 3,
        retry_delay: float = 2.0,
        error_prefix: str = "",
        screenshot_on_error: bool = True,
        **kwargs,
    ) -> Any:
        """安全执行操作，带重试机制

        Args:
            action: 要执行的异步函数
            max_retries: 最大重试次数
            retry_delay: 重试间隔（秒）
            error_prefix: 错误信息前缀
            screenshot_on_error: 失败时是否截图

        Returns:
            action的返回值

        Raises:
            RuntimeError: 所有重试都失败
        """
        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                return await action(*args, **kwargs)
            except Exception as e:
                last_error = e
                error_msg = f"{error_prefix} Attempt {attempt}/{max_retries}: {e}"
                print(f"[-] {error_msg}")

                if screenshot_on_error:
                    await self._error_screenshot(f"error_{int(time.time())}.png")

                if attempt < max_retries:
                    await asyncio.sleep(retry_delay)

        raise RuntimeError(
            f"{error_prefix} Failed after {max_retries} retries: {last_error}"
        )

    async def _error_screenshot(self, filename: str):
        """保存错误截图到 errors/ 目录"""
        try:
            errors_dir = Path("errors")
            errors_dir.mkdir(parents=True, exist_ok=True)
            path = errors_dir / filename
            await self.browser.take_screenshot(str(path))
            print(f"[*] Error screenshot saved: {path}")
        except Exception:
            pass

    # ═══════════════════════════════════════════
    # 核心操作
    # ═══════════════════════════════════════════

    async def login(
        self,
        username: str = None,
        password: str = None,
        session_file: str = "zhihu_session.json",
    ) -> bool:
        """登录知乎

        策略:
        1. 如果存在session文件，启动浏览器时自动加载
        2. 否则打开登录页面，等待用户扫码登录
        3. 登录成功后保存session

        Args:
            username: 用户名（暂不支持自动输入，预留）
            password: 密码（暂不支持自动输入，预留）
            session_file: session保存路径

        Returns:
            是否登录成功
        """
        session_path = Path(session_file)
        zhihu = self._get_zhihu_browser()

        # 步骤1: 启动浏览器（如有session文件则自动加载）
        if self.browser.page is None:
            storage_state = str(session_path) if session_path.exists() else None
            if storage_state:
                print(f"[*] Found session file: {session_path}")
            await self.browser.start(storage_state=storage_state)
            self._page = self.browser.page
            zhihu._page = self._page

        # 如果加载了session，先检查是否还有效
        if session_path.exists():
            await zhihu.navigate_to_zhihu()
            await asyncio.sleep(2)

            if await zhihu.is_logged_in():
                user = await zhihu.get_current_user()
                print(f"[+] Session restored. User: {user or 'unknown'}")
                return True
            else:
                print("[*] Session expired, need re-login")

        # 步骤2: 打开登录页面
        print("[*] Opening login page...")
        await zhihu.navigate_to_login()
        await asyncio.sleep(2)

        # 如果提供了用户名密码，尝试输入
        if username and password:
            try:
                await self._try_password_login(username, password)
            except Exception as e:
                print(f"[-] Password login failed: {e}, fallback to QR code")
                await zhihu.navigate_to_login()
                await asyncio.sleep(1)

        # 步骤3: 等待扫码登录
        print("[*] Please scan QR code to login...")
        login_success = await zhihu.wait_for_qr_scan(timeout=120)

        if login_success:
            # 保存session
            try:
                await self.browser.save_session(str(session_path))
                print(f"[+] Session saved to: {session_path}")
            except Exception as e:
                print(f"[-] Failed to save session: {e}")

        return login_success

    async def _try_password_login(self, username: str, password: str):
        """尝试账号密码登录

        知乎的登录流程可能包含验证码，稳定性不如扫码。
        """
        page = await self._get_page()

        # 切换到密码登录
        password_tab = await page.query_selector("text=密码登录")
        if password_tab:
            await password_tab.click()
            await asyncio.sleep(1)

        # 输入用户名（手机号/邮箱）
        await page.fill("input[name='username']", username)
        await asyncio.sleep(0.5)

        # 输入密码
        await page.fill("input[name='password']", password)
        await asyncio.sleep(0.5)

        # 点击登录
        login_btn = await page.query_selector("button[type='submit']")
        if login_btn:
            await login_btn.click()

        await asyncio.sleep(5)

    async def write_article(
        self,
        title: str,
        content: str,
        generate_image: bool = True,
    ) -> Article:
        """写文章

        流程:
        1. 打开写文章页面
        2. 输入标题
        3. 输入正文内容
        4. 如需配图，调用image_generator生成
        5. 插入配图
        6. 返回Article对象

        Args:
            title: 文章标题
            content: 文章正文（支持Markdown格式）
            generate_image: 是否自动生成配图

        Returns:
            Article对象
        """
        await self._ensure_browser()
        zhihu = self._get_zhihu_browser()
        article = Article(title=title, content=content)

        # 打开写文章页面
        print(f"[*] Opening write page...")
        await self._safe_execute(
            zhihu.navigate_to_write,
            error_prefix="Navigate to write page",
            max_retries=2,
        )

        # 等待编辑器加载
        await self._wait_for_editor()

        # 输入标题
        print(f"[*] Inputting title: {title}")
        await self._safe_execute(
            self._input_title, title, error_prefix="Input title"
        )

        # 输入正文
        print(f"[*] Inputting content ({len(content)} chars)")
        await self._safe_execute(
            self._input_content, content, error_prefix="Input content"
        )

        # 生成并插入配图
        if generate_image and self.image_gen:
            try:
                print("[*] Generating cover image...")
                image_path = await self.generate_and_insert_image(
                    article_title=title
                )
                article.image_path = image_path
            except Exception as e:
                print(f"[-] Image generation failed: {e}")

        return article

    async def generate_and_insert_image(
        self,
        prompt: str = None,
        article_title: str = None,
    ) -> str:
        """生成配图并插入文章

        如果提供了prompt，直接使用；
        否则根据article_title自动生成描述。

        Args:
            prompt: 图片生成prompt（英文效果更好）
            article_title: 文章标题（用于自动生成prompt）

        Returns:
            图片路径
        """
        if not self.image_gen:
            raise RuntimeError("ImageGenerator not configured")

        # 确定输出路径
        image_filename = f"cover_{int(time.time())}_{self._random_id()}.png"
        image_path = f"images/{image_filename}"
        Path("images").mkdir(parents=True, exist_ok=True)

        # 生成图片
        if prompt:
            # 使用指定prompt
            img_path = await self.image_gen.generate_by_api(prompt, image_path)
        elif article_title:
            # 根据标题生成封面
            img_path = await self.image_gen.generate_article_cover(
                title=article_title, output_path=image_path
            )
        else:
            raise ValueError("Either prompt or article_title must be provided")

        # 插入到编辑器
        await self._insert_image_to_editor(img_path)
        return img_path

    async def publish_article(self, article: Article = None) -> str:
        """发布文章

        流程:
        1. 点击发布按钮
        2. 选择"发布文章"
        3. 确认发布
        4. 等待发布成功
        5. 获取文章URL

        Args:
            article: 要发布的Article对象（可选，如果为None则发布当前编辑器内容）

        Returns:
            文章URL
        """
        page = await self._get_page()

        # 点击发布按钮
        print("[*] Clicking publish button...")
        await self._click_publish_button()
        await asyncio.sleep(2)

        # 确认发布（处理可能的弹窗）
        confirm_selectors = [
            "button:has-text('确认发布')",
            "button:has-text('发布文章')",
            "[class*='PublishPanel'] button:has-text('发布')",
            "text=确认发布",
        ]

        published = False
        for selector in confirm_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    await btn.click()
                    print(f"[*] Clicked confirm: {selector}")
                    await asyncio.sleep(3)
                    published = True
                    break
            except Exception:
                continue

        if not published:
            # 尝试直接点击发布
            try:
                await self._safe_execute(
                    self._click_publish_button, error_prefix="Retry publish"
                )
                await asyncio.sleep(3)
            except Exception:
                pass

        # 获取文章URL
        article_url = await self._get_article_url_after_publish()

        if article:
            article.url = article_url
            article.published = bool(article_url)

        if article_url:
            print(f"[+] Article published: {article_url}")
        else:
            print("[-] Could not get article URL, may need manual check")

        return article_url

    async def search_article(
        self,
        keyword: str,
        author: str = None,
    ) -> str:
        """搜索文章

        流程:
        1. 在搜索框输入关键词
        2. 筛选"文章"类型
        3. 找到匹配的文章（可选按作者筛选）
        4. 返回文章URL

        Args:
            keyword: 搜索关键词
            author: 作者名（可选筛选）

        Returns:
            文章URL
        """
        page = await self._get_page()
        zhihu = self._get_zhihu_browser()

        # 导航到搜索页面
        search_url = f"{self.BASE_URL}/search?type=content&q={keyword}"
        await page.goto(search_url, wait_until="networkidle")
        await asyncio.sleep(2)

        # 筛选"文章"类型
        article_tab_selectors = [
            "text=文章",
            "a:has-text('文章')",
            "[class*='SearchTabs'] :text('文章')",
        ]

        for selector in article_tab_selectors:
            try:
                tab = await page.wait_for_selector(selector, timeout=5000)
                if tab:
                    await tab.click()
                    await asyncio.sleep(2)
                    break
            except Exception:
                continue

        # 查找文章链接
        article_selectors = [
            "h2.ContentItem-title a",
            "[class*='ContentItem'] h2 a",
            "a[href*='/p/']",
            "[class*='SearchResult-Card'] h3 a",
        ]

        for selector in article_selectors:
            try:
                links = await page.query_selector_all(selector)
                for link in links:
                    href = await link.get_attribute("href")
                    text = await link.inner_text()

                    if href and keyword in text:
                        # 如果指定了作者，检查作者
                        if author:
                            # 尝试找到该链接附近的作者信息
                            parent = await link.evaluate(
                                "el => el.closest('[class*=\"ContentItem\"]')?.textContent"
                            )
                            if parent and author in parent:
                                full_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
                                print(f"[+] Found article: {text[:50]}... -> {full_url}")
                                return full_url
                        else:
                            full_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
                            print(f"[+] Found article: {text[:50]}... -> {full_url}")
                            return full_url
            except Exception:
                continue

        # 如果没找到，返回当前页面的第一个文章链接
        for selector in article_selectors:
            try:
                link = await page.query_selector(selector)
                if link:
                    href = await link.get_attribute("href")
                    if href:
                        return href if href.startswith("http") else f"{self.BASE_URL}{href}"
            except Exception:
                continue

        return ""

    async def comment_article(self, article_url: str, comment: str) -> bool:
        """评论文章

        流程:
        1. 打开文章页面
        2. 滚动到评论区
        3. 输入评论内容
        4. 点击发表评论

        Args:
            article_url: 文章URL
            comment: 评论内容

        Returns:
            是否成功
        """
        page = await self._get_page()

        # 打开文章
        await page.goto(article_url, wait_until="networkidle")
        await asyncio.sleep(2)

        # 滚动到评论区
        comment_section_selectors = [
            "text=评论",
            "[class*='Comment']",
            "[class*='comment']",
            "[placeholder*='评论']",
        ]

        for selector in comment_section_selectors:
            try:
                element = await page.query_selector(selector)
                if element:
                    await element.scroll_into_view_if_needed()
                    break
            except Exception:
                continue

        await asyncio.sleep(1)

        # 点击评论输入框（可能需要先点击展开）
        input_selectors = [
            "textarea[placeholder*='评论']",
            "[contenteditable='true']",
            "[class*='CommentEditor']",
            "text=写下你的评论",
        ]

        comment_input = None
        for selector in input_selectors:
            try:
                comment_input = await page.wait_for_selector(selector, timeout=5000)
                if comment_input:
                    await comment_input.click()
                    await asyncio.sleep(0.5)
                    break
            except Exception:
                continue

        if not comment_input:
            print("[-] Comment input not found")
            return False

        # 输入评论
        try:
            await comment_input.fill(comment)
            await asyncio.sleep(1)
        except Exception:
            # 某些编辑器可能需要特殊处理
            try:
                await page.keyboard.type(comment, delay=10)
            except Exception as e:
                print(f"[-] Failed to input comment: {e}")
                return False

        # 点击发送
        send_selectors = [
            "button:has-text('发布')",
            "button:has-text('发送')",
            "button:has-text('评论')",
            "[class*='Submit']",
        ]

        for selector in send_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    await btn.click()
                    await asyncio.sleep(2)
                    print("[+] Comment posted")
                    return True
            except Exception:
                continue

        return False

    async def like_article(self, article_url: str) -> bool:
        """点赞文章（点击赞同按钮）

        Args:
            article_url: 文章URL

        Returns:
            是否成功
        """
        page = await self._get_page()

        await page.goto(article_url, wait_until="networkidle")
        await asyncio.sleep(2)

        like_selectors = [
            "button:has-text('赞同')",
            "button:has-text('▲')",
            "[class*='VoteButton']",
            "button:has-text('已赞同')",  # 已经点赞过
        ]

        for selector in like_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    text = await btn.inner_text()
                    if "已赞同" in text or "已赞" in text:
                        print("[*] Already liked")
                        return True
                    await btn.click()
                    await asyncio.sleep(1)
                    print("[+] Article liked")
                    return True
            except Exception:
                continue

        return False

    async def collect_article(
        self, article_url: str, collection_name: str = None
    ) -> bool:
        """收藏文章

        Args:
            article_url: 文章URL
            collection_name: 收藏夹名称（可选，默认使用第一个收藏夹）

        Returns:
            是否成功
        """
        page = await self._get_page()

        await page.goto(article_url, wait_until="networkidle")
        await asyncio.sleep(2)

        # 点击收藏按钮
        collect_selectors = [
            "button:has-text('收藏')",
            "button:has-text('★')",
            "[class*='FavoriteButton']",
        ]

        collect_btn = None
        for selector in collect_selectors:
            try:
                collect_btn = await page.wait_for_selector(selector, timeout=5000)
                if collect_btn:
                    await collect_btn.click()
                    await asyncio.sleep(2)
                    break
            except Exception:
                continue

        if not collect_btn:
            return False

        # 选择收藏夹
        if collection_name:
            try:
                folder = await page.wait_for_selector(
                    f"text={collection_name}", timeout=5000
                )
                if folder:
                    await folder.click()
                    await asyncio.sleep(1)
            except Exception:
                pass

        # 确认收藏
        confirm_selectors = [
            "button:has-text('确定')",
            "button:has-text('收藏')",
            "button:has-text('确认')",
        ]

        for selector in confirm_selectors:
            try:
                btn = await page.query_selector(selector)
                if btn:
                    await btn.click()
                    await asyncio.sleep(1)
                    print("[+] Article collected")
                    return True
            except Exception:
                continue

        return True  # 可能已经收藏成功

    async def thank_article(self, article_url: str) -> bool:
        """喜欢文章（点击喜欢/感谢按钮）

        Args:
            article_url: 文章URL

        Returns:
            是否成功
        """
        page = await self._get_page()

        await page.goto(article_url, wait_until="networkidle")
        await asyncio.sleep(2)

        thank_selectors = [
            "button:has-text('喜欢')",
            "button:has-text('♥')",
            "button:has-text('♡')",
            "[class*='ThankButton']",
            "button:has-text('感谢')",
        ]

        for selector in thank_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    text = await btn.inner_text()
                    if "已" in text or "取消" in text:
                        print("[*] Already thanked")
                        return True
                    await btn.click()
                    await asyncio.sleep(1)
                    print("[+] Article thanked")
                    return True
            except Exception:
                continue

        return False

    # ═══════════════════════════════════════════
    # 复合任务（端到端）
    # ═══════════════════════════════════════════

    async def full_task_write_and_publish(
        self,
        title: str = None,
        topic: str = None,
    ) -> dict:
        """完整任务：自动生成文章内容 → 配图 → 发布

        如果title和content都提供，直接使用；
        如果只提供topic，使用LLM自动生成文章。

        Args:
            title: 文章标题
            topic: 文章主题（用于LLM生成）

        Returns:
            {"article_url": str, "metrics": dict}
        """
        start_time = time.time()
        metrics = {
            "duration_total": 0,
            "llm_tokens_input": 0,
            "llm_tokens_output": 0,
            "steps_total": 0,
            "steps_success": 0,
            "retries": 0,
            "success": False,
        }

        try:
            # 步骤1: 登录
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

            # 步骤2: 生成文章内容（如果需要）
            content = ""
            if topic and self.llm:
                print("\n" + "=" * 50)
                print("Step 2: Generate article content")
                print("=" * 50)
                title, content = await self._generate_article_content(topic)
                metrics["steps_total"] += 1
                metrics["steps_success"] += 1
            elif title and topic:
                title = title
                content = topic  # 直接使用提供的content
            elif not title:
                raise ValueError("Either title or topic must be provided")

            if not content:
                content = f"关于{title}的详细内容。"

            # 步骤3: 写文章
            print("\n" + "=" * 50)
            print("Step 3: Write article")
            print("=" * 50)
            article = await self.write_article(
                title=title, content=content, generate_image=True
            )
            metrics["steps_total"] += 1
            metrics["steps_success"] += 1

            # 步骤4: 发布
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
        comment: str = None,
    ) -> dict:
        """完整任务：搜索文章 → 评论 → 点赞 → 收藏 → 喜欢

        Args:
            article_title: 要搜索的文章标题
            comment: 评论内容（可选）

        Returns:
            {"success": bool, "actions": List[str], "article_url": str}
        """
        result = InteractionResult()

        try:
            # 步骤1: 登录
            login_success = await self.login()
            if not login_success:
                result.errors.append("Login failed")
                return result.__dict__

            # 步骤2: 搜索文章
            print(f"[*] Searching for article: {article_title}")
            article_url = await self.search_article(article_title)
            result.article_url = article_url

            if not article_url:
                result.errors.append("Article not found")
                return result.__dict__

            print(f"[+] Found article: {article_url}")
            result.actions.append("search")

            # 步骤3: 评论
            if comment:
                try:
                    success = await self.comment_article(article_url, comment)
                    if success:
                        result.actions.append("comment")
                        print("[+] Commented successfully")
                except Exception as e:
                    result.errors.append(f"Comment failed: {e}")

            # 步骤4: 点赞
            try:
                success = await self.like_article(article_url)
                if success:
                    result.actions.append("like")
                    print("[+] Liked successfully")
            except Exception as e:
                result.errors.append(f"Like failed: {e}")

            # 步骤5: 收藏
            try:
                success = await self.collect_article(article_url)
                if success:
                    result.actions.append("collect")
                    print("[+] Collected successfully")
            except Exception as e:
                result.errors.append(f"Collect failed: {e}")

            # 步骤6: 喜欢
            try:
                success = await self.thank_article(article_url)
                if success:
                    result.actions.append("thank")
                    print("[+] Thanked successfully")
            except Exception as e:
                result.errors.append(f"Thank failed: {e}")

            result.success = len(result.actions) > 1  # 至少搜索+一个操作

        except Exception as e:
            result.errors.append(str(e))
            traceback.print_exc()

        return result.__dict__

    # ═══════════════════════════════════════════
    # 辅助方法
    # ═══════════════════════════════════════════

    async def _wait_for_editor(self, timeout: int = 15):
        """等待编辑器加载完成

        检测标题输入框和正文编辑器的出现。

        Args:
            timeout: 超时时间（秒）
        """
        page = await self._get_page()

        editor_selectors = [
            "textarea[placeholder*=\"标题\"]",
            ".WriteIndex-titleInput textarea",
            "[contenteditable='true']",
            ".DraftEditor-root",
            "[class*='Editable-editor']",
        ]

        start = time.time()
        while time.time() - start < timeout:
            for selector in editor_selectors:
                try:
                    element = await page.query_selector(selector)
                    if element:
                        is_visible = await element.is_visible()
                        if is_visible:
                            print(f"[+] Editor loaded: {selector}")
                            return
                except Exception:
                    continue
            await asyncio.sleep(1)

        print(f"[*] Editor load timeout after {timeout}s, continuing anyway")

    async def _input_title(self, title: str):
        """输入文章标题

        定位标题输入框并填入标题。

        Args:
            title: 文章标题
        """
        page = await self._get_page()

        title_selectors = [
            "textarea[placeholder*=\"标题\"]",
            ".WriteIndex-titleInput textarea",
            "[class*='title'] textarea",
            "input[placeholder*=\"标题\"]",
        ]

        for selector in title_selectors:
            try:
                element = await page.wait_for_selector(selector, timeout=5000)
                if element:
                    await element.fill(title)
                    await asyncio.sleep(0.5)
                    return
            except Exception:
                continue

        raise RuntimeError("Title input not found")

    async def _input_content(self, content: str):
        """输入文章正文（处理富文本编辑器）

        知乎编辑器使用Draft.js，需要特殊处理。
        策略：点击编辑器区域，然后逐段输入。

        Args:
            content: 文章正文
        """
        page = await self._get_page()

        # 定位正文编辑器
        editor_selectors = [
            "[contenteditable='true']",
            ".DraftEditor-root",
            "[class*='Editable'] [contenteditable]",
            ".WriteIndex-body [contenteditable]",
        ]

        editor = None
        for selector in editor_selectors:
            try:
                editor = await page.wait_for_selector(selector, timeout=5000)
                if editor:
                    break
            except Exception:
                continue

        if not editor:
            raise RuntimeError("Content editor not found")

        # 点击编辑器获得焦点
        await editor.click()
        await asyncio.sleep(0.5)

        # 分段输入内容
        paragraphs = content.split("\n")
        for i, para in enumerate(paragraphs):
            para = para.strip()
            if not para:
                continue

            # 输入段落
            try:
                await page.keyboard.type(para, delay=5)
            except Exception:
                # 备选方案：使用JavaScript设置
                await page.evaluate(
                    f"""
                    const editor = document.querySelector('[contenteditable="true"]');
                    if (editor) {{
                        const p = document.createElement('p');
                        p.textContent = {json.dumps(para)};
                        editor.appendChild(p);
                    }}
                    """
                )

            # 按回车换行（除了最后一段）
            if i < len(paragraphs) - 1:
                await page.keyboard.press("Enter")
                await asyncio.sleep(0.2)

        await asyncio.sleep(1)

    async def _insert_image_to_editor(self, image_path: str):
        """在编辑器中插入图片

        方式: 点击编辑器图片按钮 → 选择文件 → 上传

        Args:
            image_path: 图片文件路径
        """
        page = await self._get_page()

        # 确保图片路径是绝对路径
        abs_path = os.path.abspath(image_path)
        if not os.path.exists(abs_path):
            raise FileNotFoundError(f"Image not found: {abs_path}")

        # 方式1: 点击图片按钮然后上传
        image_btn_selectors = [
            'button[aria-label="图片"]',
            "[class*='ToolButton-picture']",
            "button:has-text('图片')",
            "[title*='图片']",
        ]

        for selector in image_btn_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    await btn.click()
                    await asyncio.sleep(1)
                    break
            except Exception:
                continue

        # 等待文件选择器并上传
        file_input_selectors = [
            'input[type="file"]',
            "[class*='ImagePicker'] input[type='file']",
        ]

        for selector in file_input_selectors:
            try:
                file_input = await page.wait_for_selector(
                    selector, timeout=5000, state="attached"
                )
                if file_input:
                    await file_input.set_input_files(abs_path)
                    await asyncio.sleep(3)  # 等待上传完成
                    print(f"[+] Image inserted: {abs_path}")
                    return
            except Exception:
                continue

        # 方式2: 直接拖拽上传（备选）
        try:
            editor = await page.query_selector("[contenteditable='true']")
            if editor:
                await editor.evaluate(
                    f"""
                    async (el) => {{
                        const file = await fetch('file://{abs_path}').then(r => r.blob());
                        const dt = new DataTransfer();
                        dt.items.add(new File([file], '{os.path.basename(abs_path)}', {{type: 'image/png'}}));
                        const event = new DragEvent('drop', {{dataTransfer: dt}});
                        el.dispatchEvent(event);
                    }}
                    """
                )
                await asyncio.sleep(2)
        except Exception:
            pass

        print(f"[*] Image upload attempted: {abs_path}")

    async def _click_publish_button(self):
        """点击发布按钮"""
        page = await self._get_page()

        publish_selectors = [
            "button:has-text('发布')",
            "[class*='PublishButton']",
            "[class*='PublishPanel'] button",
            'button[type="button"]:has-text("发布")',
        ]

        for selector in publish_selectors:
            try:
                btn = await page.wait_for_selector(selector, timeout=5000)
                if btn:
                    await btn.click()
                    return
            except Exception:
                continue

        raise RuntimeError("Publish button not found")

    async def _get_article_url_after_publish(self) -> str:
        """发布后获取文章URL

        从页面URL或元素中提取文章链接。
        """
        page = await self._get_page()

        # 等待页面跳转
        await asyncio.sleep(3)

        # 方法1: 从当前URL获取
        current_url = page.url
        if "/p/" in current_url or "/article/" in current_url:
            return current_url

        # 方法2: 查找文章链接
        link_selectors = [
            "a[href*='/p/']",
            "[class*='Article'] a",
        ]

        for selector in link_selectors:
            try:
                links = await page.query_selector_all(selector)
                for link in links:
                    href = await link.get_attribute("href")
                    if href and ("/p/" in href or "zhuanlan" in href):
                        return href if href.startswith("http") else f"{self.BASE_URL}{href}"
            except Exception:
                continue

        # 方法3: 从浏览器历史获取
        try:
            urls = await page.evaluate("() => document.location.href")
            if urls and "/p/" in urls:
                return urls
        except Exception:
            pass

        return ""

    async def _generate_article_content(self, topic: str) -> Tuple[str, str]:
        """使用LLM生成文章内容

        Args:
            topic: 文章主题

        Returns:
            (title, content) 元组
        """
        if not self.llm:
            # 无LLM时使用默认内容
            title = f"关于{topic}的深度分析"
            content = f"本文探讨了{topic}的相关内容。\n\n{topic}是当前热门话题。\n\n总结来说，{topic}值得我们深入思考。"
            return title, content

        # 使用LLM生成
        prompt = f"""请为知乎写一篇关于"{topic}"的文章。

要求：
1. 标题吸引人，适合知乎风格
2. 正文结构清晰，有深度
3. 字数在500-800字之间
4. 使用Markdown格式
5. 包含小标题

请以如下格式输出：
标题：[文章标题]

正文：
[文章正文内容]
"""

        try:
            response = await self.llm.chat(prompt)
            text = response.get("content", "")

            # 解析标题和正文
            title = ""
            content = ""

            lines = text.split("\n")
            current_section = None

            for line in lines:
                if line.startswith("标题：") or line.startswith("标题:"):
                    title = line.split("：", 1)[1] if "：" in line else line.split(":", 1)[1]
                    title = title.strip()
                elif line.startswith("正文：") or line.startswith("正文:"):
                    current_section = "content"
                elif current_section == "content":
                    content += line + "\n"
                elif title and not line.startswith("正文"):
                    content += line + "\n"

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

    # ═══════════════════════════════════════════
    # 工具方法
    # ═══════════════════════════════════════════

    def _random_id(self, length: int = 6) -> str:
        """生成随机ID"""
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))

    async def close(self):
        """关闭浏览器"""
        if self.browser:
            await self.browser.stop()

    async def __aenter__(self):
        """异步上下文管理器入口"""
        await self._ensure_browser()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口"""
        await self.close()
