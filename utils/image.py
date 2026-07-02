"""图像处理工具：文生图、HTML转图片、SVG生成

提供三种方式生成文章配图:
1. API调用: 智谱CogView-3等文生图API
2. HTML渲染: 将HTML/CSS内容渲染为图片
3. SVG生成: 生成SVG矢量图

同时提供知乎文章封面图的便捷生成方法。
"""

import asyncio
import base64
import json
import os
import time
import uuid
from io import BytesIO
from pathlib import Path
from typing import Optional

import aiohttp


class ImageGenerator:
    """图片生成器 - 支持多种方式生成文章配图

    Attributes:
        api_key: 文生图API密钥
        api_base: API基础地址
    """

    def __init__(self, api_key: str = None, api_base: str = None, llm_client=None):
        """
        Args:
            api_key: 文生图API密钥（如智谱AI、通义万相），可选
            api_base: API地址
            llm_client: LLM客户端（用于生成HTML/CSS封面），可选
        """
        self.api_key = api_key
        self.api_base = api_base or "https://open.bigmodel.cn/api/paas/v4"
        self.llm = llm_client  # 用于LLM生成HTML封面

    # ═══════════════════════════════════════════
    # 方式1: API调用生成
    # ═══════════════════════════════════════════

    async def generate_by_api(
        self,
        prompt: str,
        output_path: str,
        width: int = 1024,
        height: int = 1024,
    ) -> str:
        """调用文生图API（智谱CogView-3等）生成图片

        Args:
            prompt: 图片描述（英文效果更好）
            output_path: 输出图片路径
            width: 图片宽度
            height: 图片高度

        Returns:
            图片文件路径

        Raises:
            RuntimeError: API未配置或调用失败
        """
        if not self.api_key:
            raise RuntimeError(
                "API key not configured. Set api_key or use generate_by_html instead."
            )

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        # 智谱CogView-3 格式
        payload = {
            "model": "cogview-3",
            "prompt": prompt,
            "n": 1,
            "size": f"{width}x{height}",
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.api_base}/images/generations",
                    headers=headers,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as response:
                    if response.status != 200:
                        text = await response.text()
                        raise RuntimeError(
                            f"Image API error: {response.status} - {text}"
                        )

                    result = await response.json()

                    # 解析返回的图片数据
                    image_data = None
                    if "data" in result and len(result["data"]) > 0:
                        image_item = result["data"][0]
                        if "url" in image_item:
                            # 下载图片URL
                            image_url = image_item["url"]
                            async with session.get(image_url) as img_resp:
                                image_data = await img_resp.read()
                        elif "b64_json" in image_item:
                            image_data = base64.b64decode(image_item["b64_json"])
                    else:
                        raise RuntimeError(f"Unexpected API response: {result}")

                    if image_data:
                        with open(output_path, "wb") as f:
                            f.write(image_data)
                        return str(output_path)
                    else:
                        raise RuntimeError("No image data in API response")

        except aiohttp.ClientError as e:
            raise RuntimeError(f"HTTP error calling image API: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to generate image via API: {e}")

    # ═══════════════════════════════════════════
    # 方式2: HTML渲染生成
    # ═══════════════════════════════════════════

    def generate_by_html(
        self,
        html_content: str,
        output_path: str,
        width: int = 800,
        height: int = 600,
    ) -> str:
        """将HTML内容渲染为图片

        使用Playwright截图HTML内容。注意：此为同步方法，
        内部会创建临时事件循环。

        Args:
            html_content: 完整HTML字符串（包含<style>）
            output_path: 输出图片路径
            width: 视口宽度
            height: 视口高度

        Returns:
            图片文件路径
        """
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            import asyncio

            loop = asyncio.get_event_loop()
            if loop.is_running():
                # 如果在已有事件循环中，使用nest_asyncio
                import nest_asyncio

                nest_asyncio.apply()
                return loop.run_until_complete(
                    self._generate_by_html_async(
                        html_content, output_path, width, height
                    )
                )
            else:
                return loop.run_until_complete(
                    self._generate_by_html_async(
                        html_content, output_path, width, height
                    )
                )
        except RuntimeError:
            # 无事件循环时新建
            return asyncio.run(
                self._generate_by_html_async(
                    html_content, output_path, width, height
                )
            )

    async def _generate_by_html_async(
        self, html_content: str, output_path: Path, width: int, height: int
    ) -> str:
        """HTML转图片的异步实现"""
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(
                viewport={"width": width, "height": height}
            )

            # 加载HTML内容
            await page.set_content(html_content, wait_until="networkidle")
            await asyncio.sleep(0.5)  # 等待渲染完成

            # 截取内容区域
            await page.screenshot(path=str(output_path), full_page=True)
            await browser.close()

        return str(output_path)

    # ═══════════════════════════════════════════
    # 方式3: SVG生成
    # ═══════════════════════════════════════════

    def generate_by_svg(self, svg_content: str, output_path: str) -> str:
        """保存SVG矢量图

        如果输出路径是.png，则自动渲染为PNG格式。
        如果是.svg，则直接保存。

        Args:
            svg_content: SVG字符串（包含<svg>标签）
            output_path: 输出路径（.svg或.png）

        Returns:
            文件路径
        """
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        if output_path.suffix.lower() == ".svg":
            # 直接保存SVG
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(svg_content)
            return str(output_path)

        elif output_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
            # 将SVG渲染为图片
            html_content = f"""
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="UTF-8">
                <style>
                    body {{ margin: 0; display: flex; justify-content: center; align-items: center; }}
                    svg {{ max-width: 100%; max-height: 100%; }}
                </style>
            </head>
            <body>
                {svg_content}
            </body>
            </html>
            """
            return self.generate_by_html(
                html_content, str(output_path), width=1200, height=630
            )
        else:
            raise ValueError(f"Unsupported output format: {output_path.suffix}")

    # ═══════════════════════════════════════════
    # 文章封面图生成
    # ═══════════════════════════════════════════

    async def generate_article_cover(
        self,
        title: str,
        subtitle: str = "",
        output_path: str = "cover.png",
    ) -> str:
        """生成文章封面图 - 根据标题自动生成配图

        三种方式（按优先级）：
        1. 有LLM客户端：用Kimi生成精美的HTML/CSS封面 ← 推荐，免费
        2. 有文生图API Key：调用智谱CogView等API
        3. 无配置：使用默认HTML/CSS模板生成

        Args:
            title: 文章标题
            subtitle: 副标题
            output_path: 输出图片路径

        Returns:
            图片文件路径
        """
        # 方式1：有LLM时，用LLM生成精美HTML封面（推荐）
        if self.llm:
            try:
                print(f"  [*] LLM 生成精美封面: '{title[:30]}...'")
                return await self._generate_cover_by_llm(title, subtitle, output_path)
            except Exception as e:
                print(f"  [*] LLM cover failed: {e}, falling back to template HTML")

        # 方式2：有文生图API Key时，调用API
        if self.api_key:
            try:
                prompt = self._title_to_prompt(title)
                return await self.generate_by_api(prompt, output_path)
            except Exception as e:
                print(f"  [*] API image generation failed: {e}, falling back to HTML")

        # 方式3：默认HTML/CSS模板
        html_content = self._build_cover_html(title, subtitle)
        return self.generate_by_html(
            html_content, output_path, width=1200, height=630
        )

    async def _generate_cover_by_llm(
        self, title: str, subtitle: str = "", output_path: str = "cover.png"
    ) -> str:
        """用LLM生成精美的HTML/CSS封面

        让Kimi根据文章标题生成创意HTML/CSS代码，
        然后用Playwright截图成图片。完全免费，无需额外API Key。

        Args:
            title: 文章标题
            subtitle: 副标题
            output_path: 输出图片路径

        Returns:
            图片文件路径
        """
        if not self.llm:
            raise RuntimeError("LLM client not configured")

        # 构建prompt让LLM生成HTML封面代码
        prompt = f"""请为文章"{title}"生成一个精美的HTML封面代码。

要求：
1. 使用现代、美观的设计风格
2. 包含渐变背景、装饰元素
3. 标题排版醒目，适合作为文章封面
4. 使用中文网页安全字体
5. 画布尺寸 1200x630 像素
6. 只输出纯HTML代码（包含<style>），不要输出任何解释文字
7. 不要引用外部资源（字体用系统默认）
8. 颜色搭配要和谐，有设计感

格式要求：
- 输出以 <!DOCTYPE html> 开头
- 以 </html> 结尾
- 中间不要有任何其他文字
"""
        # 调用LLM
        response = await self.llm.chat(prompt)
        if hasattr(response, "content"):
            html_content = response.content
        elif hasattr(response, "get"):
            html_content = response.get("content", "")
        else:
            html_content = str(response)

        # 提取HTML代码（去掉可能的markdown代码块标记）
        html_content = html_content.strip()
        if html_content.startswith("```html"):
            html_content = html_content[7:]
        if html_content.startswith("```"):
            html_content = html_content[3:]
        if html_content.endswith("```"):
            html_content = html_content[:-3]
        html_content = html_content.strip()

        # 确保是完整HTML
        if not html_content.startswith("<"):
            raise RuntimeError("LLM did not return valid HTML")

        # 用Playwright截图
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page(
                viewport={"width": 1200, "height": 630}
            )
            await page.set_content(html_content, wait_until="networkidle")
            await asyncio.sleep(1)  # 等待渲染
            await page.screenshot(path=str(output_path))
            await browser.close()

        print(f"  [+] LLM封面生成完成: {output_path}")
        return str(output_path)

    def _build_cover_html(self, title: str, subtitle: str = "") -> str:
        """构建封面HTML

        使用渐变背景和优美排版生成封面。
        """
        # 生成渐变色（基于标题哈希）
        import hashlib

        hash_val = int(hashlib.md5(title.encode()).hexdigest(), 16)
        hue1 = hash_val % 360
        hue2 = (hue1 + 40) % 360

        gradient = f"linear-gradient(135deg, hsl({hue1}, 70%, 50%), hsl({hue2}, 80%, 40%))"

        subtitle_html = f'<p style="font-size: 24px; color: rgba(255,255,255,0.8); margin-top: 16px;">{subtitle}</p>' if subtitle else ""

        html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;700&display=swap');
        body {{
            margin: 0;
            padding: 0;
            width: 1200px;
            height: 630px;
            background: {gradient};
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            font-family: 'Noto Sans SC', sans-serif;
            color: white;
            text-align: center;
            position: relative;
            overflow: hidden;
        }}
        .decoration {{
            position: absolute;
            top: -100px;
            right: -100px;
            width: 400px;
            height: 400px;
            border-radius: 50%;
            background: rgba(255,255,255,0.1);
        }}
        .decoration2 {{
            position: absolute;
            bottom: -150px;
            left: -100px;
            width: 500px;
            height: 500px;
            border-radius: 50%;
            background: rgba(255,255,255,0.08);
        }}
        h1 {{
            font-size: 56px;
            font-weight: 700;
            margin: 0 60px;
            line-height: 1.3;
            text-shadow: 2px 2px 4px rgba(0,0,0,0.2);
            z-index: 1;
        }}
        .divider {{
            width: 100px;
            height: 4px;
            background: rgba(255,255,255,0.6);
            margin: 24px auto;
            border-radius: 2px;
            z-index: 1;
        }}
        .subtitle {{
            font-size: 24px;
            color: rgba(255,255,255,0.85);
            margin-top: 8px;
            z-index: 1;
        }}
        .brand {{
            position: absolute;
            bottom: 30px;
            right: 40px;
            font-size: 16px;
            color: rgba(255,255,255,0.5);
            z-index: 1;
        }}
    </style>
</head>
<body>
    <div class="decoration"></div>
    <div class="decoration2"></div>
    <h1>{title}</h1>
    <div class="divider"></div>
    {subtitle_html}
    <div class="brand">AI Generated</div>
</body>
</html>"""
        return html

    def _title_to_prompt(self, title: str) -> str:
        """将文章标题转换为英文图片生成prompt

        简单转换策略：如果是中文标题，添加通用英文描述前缀。
        """
        # 判断是否包含中文字符
        has_chinese = any("\u4e00" <= ch <= "\u9fff" for ch in title)

        if has_chinese:
            # 使用通用英文描述 + 主题提取
            return (
                f"A professional, modern illustration related to '{title}', "
                f"clean design, high quality, suitable for article cover, "
                f"digital art style, vibrant colors, no text"
            )
        else:
            return (
                f"A professional illustration about {title}, "
                f"modern design, high quality article cover, "
                f"digital art, vibrant colors, no text"
            )

    # ═══════════════════════════════════════════
    # 便捷方法
    # ═══════════════════════════════════════════

    def generate_gradient_cover(
        self, title: str, subtitle: str = "", output_path: str = "cover.png"
    ) -> str:
        """生成渐变封面图（纯HTML/CSS，无需API）

        最快的封面生成方式，适合批量处理。
        """
        html_content = self._build_cover_html(title, subtitle)
        return self.generate_by_html(
            html_content, output_path, width=1200, height=630
        )

    async def generate_diagram_svg(
        self,
        diagram_type: str,
        data: dict,
        output_path: str = "diagram.svg",
    ) -> str:
        """生成SVG图表（流程图、饼图、柱状图等）

        Args:
            diagram_type: 图表类型 (flowchart/pie/bar)
            data: 图表数据
            output_path: 输出路径

        Returns:
            SVG文件路径
        """
        if diagram_type == "flowchart":
            svg = self._build_flowchart_svg(data)
        elif diagram_type == "pie":
            svg = self._build_pie_svg(data)
        elif diagram_type == "bar":
            svg = self._build_bar_svg(data)
        else:
            raise ValueError(f"Unsupported diagram type: {diagram_type}")

        return self.generate_by_svg(svg, output_path)

    def _build_flowchart_svg(self, data: dict) -> str:
        """构建流程图SVG"""
        nodes = data.get("nodes", [])
        connections = data.get("connections", [])

        svg_width = 800
        svg_height = max(400, len(nodes) * 80 + 40)

        # 简单垂直布局
        node_elements = []
        connection_elements = []

        for i, node in enumerate(nodes):
            x = svg_width // 2 - 100
            y = 40 + i * 80
            text = node.get("text", f"Step {i+1}")
            color = node.get("color", "#4A90D9")

            # 节点矩形
            node_elements.append(
                f'<rect x="{x}" y="{y}" width="200" height="50" '
                f'rx="8" fill="{color}" stroke="white" stroke-width="2"/>'
            )
            # 节点文字
            node_elements.append(
                f'<text x="{x+100}" y="{y+30}" text-anchor="middle" '
                f'fill="white" font-size="14" font-family="sans-serif">{text}</text>'
            )

            # 连接线
            if i < len(nodes) - 1:
                connection_elements.append(
                    f'<line x1="{x+100}" y1="{y+50}" x2="{x+100}" y2="{y+80}" '
                    f'stroke="#ccc" stroke-width="2" marker-end="url(#arrowhead)"/>'
                )

        arrow_marker = """
        <marker id="arrowhead" markerWidth="10" markerHeight="7"
                refX="10" refY="3.5" orient="auto">
            <polygon points="0 0, 10 3.5, 0 7" fill="#ccc"/>
        </marker>
        """

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{svg_width}" height="{svg_height}" viewBox="0 0 {svg_width} {svg_height}">
            <defs>{arrow_marker}</defs>
            <rect width="100%" height="100%" fill="#fafafa"/>
            {"".join(connection_elements)}
            {"".join(node_elements)}
        </svg>"""

        return svg

    def _build_pie_svg(self, data: dict) -> str:
        """构建饼图SVG"""
        items = data.get("items", [])
        colors = ["#FF6B6B", "#4ECDC4", "#45B7D1", "#FFA07A", "#98D8C8", "#F7DC6F"]

        total = sum(item.get("value", 0) for item in items)
        if total == 0:
            return '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><text x="200" y="150" text-anchor="middle">No data</text></svg>'

        cx, cy = 200, 150
        radius = 120

        slices = []
        legend = []
        start_angle = 0

        for i, item in enumerate(items):
            angle = (item["value"] / total) * 360
            end_angle = start_angle + angle

            # 计算弧形路径
            x1 = cx + radius * (start_angle * 3.14159 / 180)
            y1 = cy - radius * (start_angle * 3.14159 / 180)
            x2 = cx + radius * (end_angle * 3.14159 / 180)
            y2 = cy - radius * (end_angle * 3.14159 / 180)

            large_arc = 1 if angle > 180 else 0

            path = (
                f'M {cx} {cy} L {x1:.2f} {y1:.2f} '
                f'A {radius} {radius} 0 {large_arc} 1 {x2:.2f} {y2:.2f} Z'
            )

            color = item.get("color", colors[i % len(colors)])
            slices.append(f'<path d="{path}" fill="{color}" stroke="white" stroke-width="2"/>')

            # 图例
            legend_x = 350
            legend_y = 50 + i * 25
            legend.append(f'<rect x="{legend_x}" y="{legend_y}" width="15" height="15" fill="{color}"/>')
            legend.append(
                f'<text x="{legend_x+20}" y="{legend_y+12}" font-size="12" font-family="sans-serif">{item.get("label", "")}</text>'
            )

            start_angle = end_angle

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="500" height="300" viewBox="0 0 500 300">
            <rect width="100%" height="100%" fill="#fafafa"/>
            {"".join(slices)}
            {"".join(legend)}
        </svg>"""

        return svg

    def _build_bar_svg(self, data: dict) -> str:
        """构建柱状图SVG"""
        items = data.get("items", [])
        colors = ["#4A90D9", "#50C878", "#FF6B6B", "#FFA07A", "#45B7D1"]

        if not items:
            return '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><text x="200" y="150" text-anchor="middle">No data</text></svg>'

        max_value = max(item.get("value", 0) for item in items)
        chart_width = 600
        chart_height = 400
        bar_width = min(80, (chart_width - 100) // len(items) - 20)
        chart_bottom = chart_height - 60
        chart_top = 40

        bars = []
        labels = []

        for i, item in enumerate(items):
            value = item.get("value", 0)
            label = item.get("label", "")
            color = item.get("color", colors[i % len(colors)])

            bar_height = (value / max_value) * (chart_bottom - chart_top) if max_value > 0 else 0
            x = 50 + i * (bar_width + 20) + 20
            y = chart_bottom - bar_height

            bars.append(
                f'<rect x="{x}" y="{y}" width="{bar_width}" height="{bar_height}" '
                f'fill="{color}" rx="4"/>'
            )
            bars.append(
                f'<text x="{x + bar_width/2}" y="{y - 8}" text-anchor="middle" '
                f'font-size="12" fill="#333">{value}</text>'
            )
            labels.append(
                f'<text x="{x + bar_width/2}" y="{chart_bottom + 20}" text-anchor="middle" '
                f'font-size="12" fill="#666">{label}</text>'
            )

        # 坐标轴
        axes = (
            f'<line x1="40" y1="{chart_bottom}" x2="{chart_width-20}" y2="{chart_bottom}" stroke="#ccc" stroke-width="2"/>'
            f'<line x1="40" y1="{chart_top}" x2="40" y2="{chart_bottom}" stroke="#ccc" stroke-width="2"/>'
        )

        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{chart_width}" height="{chart_height}" viewBox="0 0 {chart_width} {chart_height}">
            <rect width="100%" height="100%" fill="#fafafa"/>
            {axes}
            {"".join(bars)}
            {"".join(labels)}
        </svg>"""

        return svg
