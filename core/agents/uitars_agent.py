"""UI-TARS Agent封装

UI-TARS-desktop 是字节跳动开源的多模态AI Agent工具，
基于视觉语言模型实现GUI自动化操作。

支持两种调用模式：
    1. SDK模式: 通过 ui-tars-sdk Python包调用（优先）
    2. HTTP模式: 通过OpenAI兼容API调用本地vLLM服务（降级）

安装:
    pip install ui-tars-sdk
    或:
    pip install ui-tars

GitHub: https://github.com/bytedance/UI-TARS-desktop

配置示例 (.env):
    UITARS_MODE=sdk  # sdk 或 http
    UITARS_SDK_MODEL=ui-tars-1.5-7b
    UITARS_HTTP_BASE_URL=http://localhost:8000/v1
    UITARS_HTTP_MODEL=ui-tars-1.5-7b
    UITARS_API_KEY=your-api-key
"""

import asyncio
import base64
import json
from typing import Dict, Any, Optional, List

from .base_agent import BaseAgent


class UITarsAgent(BaseAgent):
    """UI-TARS Agent封装

    提供视觉理解、元素识别、动作决策、错误分析能力。
    支持SDK和HTTP API两种调用方式，SDK模式优先，
    HTTP模式作为降级方案。

    属性:
        mode: 调用模式，"sdk" 或 "http"
        client: SDK客户端实例（SDK模式）
        base_url: API基础URL（HTTP模式）
        api_key: API密钥（HTTP模式）
        model: 模型名称（HTTP模式）
    """

    def __init__(self, config: Dict[str, Any]):
        """初始化UI-TARS Agent

        Args:
            config: 配置字典，需包含UITARS相关配置项
        """
        super().__init__(config)
        self.name = "ui-tars"
        self.mode = self._cfg("uitars_mode", "UITARS_MODE", "http")  # sdk 或 http
        self.client = None
        self.base_url = ""
        self.api_key = ""
        self.model = ""
        self._init_client()

    def _cfg(self, lower_key: str, upper_key: str, default: str = "") -> str:
        """读取配置项，同时支持大小写键名

        pydantic-settings的to_dict()返回小写键名，
        但直接传入的配置可能使用大写键名。
        """
        return self.config.get(lower_key) or self.config.get(upper_key, default)

    def _init_client(self):
        """初始化UI-TARS客户端

        优先尝试SDK模式，如果ui-tars-sdk未安装则降级到HTTP模式。
        HTTP模式始终初始化，实际可用性由health_check确定。
        """
        if self.mode == "sdk":
            try:
                from ui_tars import TARSClient
                self.client = TARSClient(
                    base_url=self._cfg("uitars_http_base_url", "UITARS_HTTP_BASE_URL", "http://localhost:8000/v1"),
                    api_key=self._cfg("uitars_api_key", "UITARS_API_KEY", "")
                )
                self.available = True
                print(f"[Agent] UI-TARS SDK模式初始化成功")
            except ImportError:
                print("[Agent] ui-tars-sdk 未安装，降级到HTTP模式")
                self.mode = "http"

        if self.mode == "http":
            # HTTP API模式：直接调用OpenAI兼容API
            self.base_url = self._cfg("uitars_http_base_url", "UITARS_HTTP_BASE_URL", "http://localhost:8000/v1")
            self.api_key = self._cfg("uitars_api_key", "UITARS_API_KEY", "")
            self.model = self._cfg("uitars_http_model", "UITARS_HTTP_MODEL", "ui-tars-1.5-7b")
            self.available = True  # HTTP模式始终尝试，实际可用性由health_check确定
            print(f"[Agent] UI-TARS HTTP模式初始化: {self.base_url}")

    async def perceive(self, screenshot: bytes, context: str = "") -> Dict[str, Any]:
        """感知屏幕状态

        发送截图给UI-TARS，返回元素识别结果和页面描述。

        Args:
            screenshot: 屏幕截图（PNG bytes）
            context: 上下文描述，如"知乎登录页面"

        Returns:
            {"elements": [...], "description": "...", "status": "ok/error"}
        """
        if not self.available:
            return {"status": "error", "message": "UI-TARS Agent不可用"}

        try:
            img_b64 = base64.b64encode(screenshot).decode("utf-8")

            if self.mode == "sdk" and self.client:
                response = await self._sdk_perceive(img_b64, context)
            else:
                response = await self._http_perceive(img_b64, context)

            return response
        except Exception as e:
            return {"status": "error", "message": f"感知失败: {str(e)}"}

    async def _sdk_perceive(self, img_b64: str, context: str) -> Dict[str, Any]:
        """SDK方式感知屏幕

        通过ui-tars-sdk调用模型分析屏幕截图。

        Args:
            img_b64: Base64编码的截图
            context: 上下文描述

        Returns:
            解析后的元素识别结果
        """
        try:
            # SDK模式调用
            result = await asyncio.to_thread(
                self.client.analyze,
                image=img_b64,
                context=context
            )
            return {
                "status": "ok",
                "elements": result.get("elements", []),
                "description": result.get("description", ""),
                "raw": result
            }
        except Exception as e:
            return {"status": "error", "message": f"SDK调用失败: {str(e)}"}

    async def _http_perceive(self, img_b64: str, context: str) -> Dict[str, Any]:
        """HTTP API方式感知屏幕

        通过OpenAI兼容API调用vLLM服务分析屏幕截图。

        Args:
            img_b64: Base64编码的截图
            context: 上下文描述

        Returns:
            解析后的元素识别结果
        """
        import aiohttp

        prompt = f"""分析这张屏幕截图。{context}
请识别页面上的关键元素（按钮、输入框、链接、下拉菜单等），并描述当前页面状态。
返回JSON格式：
{{
    "elements": [
        {{"type": "button", "text": "登录", "location": "右上角", "bbox": [100, 200, 150, 230]}},
        {{"type": "input", "text": "用户名", "location": "中央", "bbox": [300, 400, 500, 430]}}
    ],
    "description": "当前页面是登录界面",
    "status": "ok"
}}"""

        return await self._call_vlm_api(img_b64, prompt)

    async def _call_vlm_api(self, img_b64: str, prompt: str) -> Dict[str, Any]:
        """调用VLM API

        通用的HTTP API调用方法，支持OpenAI兼容格式。

        Args:
            img_b64: Base64编码的图片
            prompt: 提示词

        Returns:
            API响应解析结果
        """
        import aiohttp

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "你是一个GUI分析助手，专门分析屏幕截图。请严格返回JSON格式。"
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{img_b64}"}
                        },
                        {"type": "text", "text": prompt}
                    ]
                }
            ],
            "max_tokens": 2048,
            "temperature": 0.2
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=60)
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        content = data["choices"][0]["message"]["content"]
                        # 尝试解析JSON
                        try:
                            # 清理可能的markdown代码块标记
                            clean_content = content.strip()
                            if clean_content.startswith("```json"):
                                clean_content = clean_content[7:]
                            if clean_content.startswith("```"):
                                clean_content = clean_content[3:]
                            if clean_content.endswith("```"):
                                clean_content = clean_content[:-3]
                            clean_content = clean_content.strip()

                            result = json.loads(clean_content)
                            result.setdefault("status", "ok")
                            return result
                        except (json.JSONDecodeError, KeyError):
                            return {
                                "status": "ok",
                                "description": content,
                                "elements": [],
                                "raw_response": content
                            }
                    else:
                        error_text = await resp.text()
                        return {
                            "status": "error",
                            "message": f"HTTP {resp.status}: {error_text}"
                        }
        except asyncio.TimeoutError:
            return {"status": "error", "message": "API调用超时（60秒）"}
        except Exception as e:
            return {"status": "error", "message": f"API调用异常: {str(e)}"}

    async def decide_action(
        self,
        goal: str,
        screenshot: bytes,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """决策下一步动作

        根据任务目标和当前屏幕状态，决策下一步操作。

        Args:
            goal: 目标描述，如"点击登录按钮"
            screenshot: 屏幕截图（PNG bytes）
            history: 历史动作记录，用于上下文决策

        Returns:
            {
                "action": "click",
                "params": {"x": 100, "y": 200},
                "confidence": 0.95,
                "reason": "登录按钮在坐标(100, 200)处"
            }
        """
        if not self.available:
            return {"status": "error", "message": "Agent不可用"}

        try:
            img_b64 = base64.b64encode(screenshot).decode("utf-8")

            history_str = ""
            if history:
                for i, h in enumerate(history[-5:]):  # 最近5步
                    action = h.get("action", "?")
                    result = h.get("result", "?")
                    history_str += f"{i + 1}. {action} -> {result}\n"

            prompt = f"""当前任务: {goal}
历史动作:
{history_str}

请根据当前屏幕状态，决定下一步动作。

可选动作:
- click(x, y): 点击指定坐标
- type(text): 输入文本
- scroll(direction, amount): 滚动页面，direction为up/down/left/right
- hotkey(keys): 按下快捷键，如hotkey(["ctrl", "c"])
- wait(seconds): 等待指定秒数
- finished(): 任务完成

返回JSON格式:
{{
    "action": "click",
    "params": {{"x": 100, "y": 200}},
    "confidence": 0.95,
    "reason": "登录按钮在坐标(100, 200)处"
}}"""

            if self.mode == "sdk" and self.client:
                # SDK模式：使用专门的action决策接口
                return await self._sdk_decide_action(img_b64, goal, history_str)
            else:
                return await self._http_perceive(img_b64, prompt)

        except Exception as e:
            return {"status": "error", "message": f"决策失败: {str(e)}"}

    async def _sdk_decide_action(
        self, img_b64: str, goal: str, history_str: str
    ) -> Dict[str, Any]:
        """SDK方式决策动作

        Args:
            img_b64: Base64编码的截图
            goal: 目标描述
            history_str: 格式化的历史动作字符串

        Returns:
            决策结果
        """
        try:
            result = await asyncio.to_thread(
                self.client.decide_action,
                image=img_b64,
                goal=goal,
                history=history_str
            )
            return {
                "status": "ok",
                "action": result.get("action", "unknown"),
                "params": result.get("params", {}),
                "confidence": result.get("confidence", 0.5),
                "reason": result.get("reason", ""),
                "raw": result
            }
        except Exception as e:
            return {"status": "error", "message": f"SDK决策失败: {str(e)}"}

    async def analyze_error(
        self,
        screenshot: bytes,
        error_info: str,
        history: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """分析错误原因

        当操作失败时，分析屏幕截图和错误信息，
        提供错误原因和恢复动作建议。

        Args:
            screenshot: 错误时的屏幕截图（PNG bytes）
            error_info: 错误信息描述
            history: 历史动作记录

        Returns:
            {
                "cause": "弹窗遮挡了目标元素",
                "recovery_actions": [
                    {"action": "click", "target": "关闭按钮"}
                ],
                "confidence": 0.9
            }
        """
        if not self.available:
            return {"status": "error", "message": "Agent不可用"}

        try:
            img_b64 = base64.b64encode(screenshot).decode("utf-8")

            history_str = ""
            if history:
                for i, h in enumerate(history[-5:]):
                    action = h.get("action", "?")
                    result = h.get("result", "?")
                    history_str += f"{i + 1}. {action} -> {result}\n"

            prompt = f"""操作失败信息: {error_info}
历史动作:
{history_str}

请分析屏幕截图，判断失败原因并给出恢复建议。

常见错误原因:
- 弹窗/对话框遮挡
- 页面加载未完成
- 元素位置变化
- 需要登录/认证
- 网络错误

返回JSON格式:
{{
    "cause": "弹窗遮挡了目标元素",
    "recovery_actions": [
        {{"action": "click", "target": "关闭按钮", "params": {{"x": 500, "y": 300}}}},
        {{"action": "wait", "params": {{"seconds": 2}}}}
    ],
    "confidence": 0.9
}}"""

            return await self._http_perceive(img_b64, prompt)

        except Exception as e:
            return {"status": "error", "message": f"错误分析失败: {str(e)}"}

    async def health_check(self) -> bool:
        """检查Agent是否可用

        HTTP模式：检查API服务是否可达
        SDK模式：检查客户端是否初始化成功

        Returns:
            True: Agent可用
            False: Agent不可用
        """
        if self.mode == "http":
            import aiohttp
            try:
                async with aiohttp.ClientSession() as session:
                    headers = {"Authorization": f"Bearer {self.api_key}"}
                    async with session.get(
                        f"{self.base_url}/models",
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=5)
                    ) as resp:
                        is_healthy = resp.status == 200
                        self.available = is_healthy
                        return is_healthy
            except Exception:
                self.available = False
                return False

        # SDK模式
        sdk_healthy = self.client is not None
        self.available = sdk_healthy
        return sdk_healthy
