"""LLM API封装，支持DeepSeek/Kimi等兼容OpenAI API的模型。

本模块提供了 ``LLMClient`` 类，用于与 OpenAI 兼容格式的 LLM 服务进行
异步通信，并统一封装响应解析、费用估算等功能。

Supported models:
    - deepseek-chat (default)
    - deepseek-reasoner
    - moonshot-v1-8k / moonshot-v1-32k / moonshot-v1-128k (Kimi)
    - 其他兼容 OpenAI Chat Completion API 的模型

Usage:
    client = LLMClient(api_key="sk-xxx", base_url="https://api.deepseek.com/v1")
    response = await client.chat(
        messages=[{"role": "user", "content": "你好"}]
    )
    print(response.content, response.usage, response.cost)
"""

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import aiohttp
from loguru import logger

# ---- 模型定价表：每 1K Token 的价格（人民币元） ----
# 格式: (input_price_per_1k, output_price_per_1k)
_PRICING_TABLE: Dict[str, tuple[float, float]] = {
    # DeepSeek 系列
    "deepseek-chat": (0.001, 0.002),
    "deepseek-reasoner": (0.004, 0.016),
    # Kimi (Moonshot) 系列
    "moonshot-v1-8k": (0.006, 0.006),
    "moonshot-v1-32k": (0.012, 0.012),
    "moonshot-v1-128k": (0.024, 0.024),
    "moonshot-v1-8k-250228": (0.006, 0.006),
    "moonshot-v1-32k-250228": (0.012, 0.012),
    "moonshot-v1-128k-250228": (0.024, 0.024),
    "moonshot-v1-1m-250228": (0.024, 0.024),
    # 通义千问系列
    "qwen-turbo": (0.0005, 0.002),
    "qwen-plus": (0.0008, 0.002),
    "qwen-max": (0.004, 0.012),
    # GPT 系列 (以人民币计价，按汇率 ~7.2 估算)
    "gpt-3.5-turbo": (0.0108, 0.0144),
    "gpt-4": (0.252, 0.504),
    "gpt-4-turbo": (0.072, 0.216),
    "gpt-4o": (0.036, 0.108),
}


@dataclass
class LLMResponse:
    """LLM 调用的标准化响应。

    Attributes:
        content: 模型生成的文本内容。
        usage: Token 使用统计，格式为 {"prompt_tokens": int, "completion_tokens": int}。
        cost: 本次调用估算费用（人民币元）。
    """

    content: str
    usage: Dict[str, int]
    cost: float


class LLMClient:
    """异步 LLM 客户端，兼容 OpenAI API 格式。

    Attributes:
        api_key: API 密钥。
        base_url: API 基础 URL，必须以 ``/v1`` 结尾。
        model: 模型名称，用于路由到正确的模型端点。

    Example:
        >>> client = LLMClient(
        ...     api_key="sk-xxxxx",
        ...     base_url="https://api.deepseek.com/v1",
        ...     model="deepseek-chat",
        ... )
        >>> resp = await client.chat([{"role": "user", "content": "你好"}])
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str = "deepseek-chat",
    ) -> None:
        self.api_key = api_key
        # 标准化 base_url：确保末尾没有 /，后面统一拼接
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._session: Optional[aiohttp.ClientSession] = None
        logger.info(f"LLMClient initialized: model={model}, base_url={self.base_url}")

    async def _get_session(self) -> aiohttp.ClientSession:
        """获取或创建 ``aiohttp.ClientSession``（延迟初始化）。"""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=120),
            )
        return self._session

    @property
    def supports_vision(self) -> bool:
        """当前模型是否支持视觉（图片输入）。"""
        vision_models = [
            "moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k",
            "gpt-4o", "gpt-4-vision", "gpt-4-turbo",
            "claude-3", "gemini",
        ]
        return any(vm in self.model.lower() for vm in vision_models)

    def _prepare_messages(self, messages) -> List[Dict[str, Any]]:
        """准备消息列表，支持多模态格式。

        - 字符串自动包装为消息列表
        - content 为列表（多模态）时保持原样
        - content 为字符串时保持原样
        """
        if isinstance(messages, str):
            return [{"role": "user", "content": messages}]
        return messages

    def _serialize_payload(self, payload: Dict[str, Any]) -> str:
        """序列化请求体，处理多模态消息中的非 JSON 可序列化类型。"""
        import json

        def convert(obj):
            if isinstance(obj, dict):
                return {k: convert(v) for k, v in obj.items()}
            elif isinstance(obj, list):
                return [convert(item) for item in obj]
            elif isinstance(obj, bytes):
                return obj.decode("utf-8", errors="replace")
            return obj

        return json.dumps(convert(payload), ensure_ascii=False)

    async def chat(
        self,
        messages,
        temperature: float = 0.7,
        timeout: int = 60,
        **extra_params: Any,
    ) -> LLMResponse:
        """异步调用 LLM 聊天接口（支持多模态）。

        Args:
            messages: OpenAI 格式的消息列表。支持：
                - 字符串：自动包装为 ``[{"role": "user", "content": ...}]``
                - 标准列表：``[{"role": "user", "content": "..."}]``
                - 多模态列表：``[{"role": "user", "content": [{"type": "text", ...}, {"type": "image_url", ...}]}]``
            temperature: 采样温度，范围 0~2，默认 0.7。
            timeout: 单次请求超时（秒），默认 60。
            **extra_params: 透传给 API 的额外参数。

        Returns:
            标准化的 ``LLMResponse`` 对象。

        Raises:
            asyncio.TimeoutError: 当请求超时时抛出。
            aiohttp.ClientError: 当网络或 HTTP 异常时抛出。
            ValueError: 当 API 返回非预期格式时抛出。
        """
        messages = self._prepare_messages(messages)

        session = await self._get_session()
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        payload.update(extra_params)

        url = f"{self.base_url}/chat/completions"
        logger.debug(
            f"LLM request: model={self.model}, messages={len(messages)}, "
            f"temperature={temperature}"
        )

        try:
            # 使用序列化后的 JSON 字符串发送，支持多模态消息
            json_body = self._serialize_payload(payload)
            async with session.post(
                url, data=json_body, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    raise aiohttp.ClientResponseError(
                        resp.request_info,
                        resp.history,
                        status=resp.status,
                        message=f"LLM API error: {text}",
                    )
                data = await resp.json()
        except asyncio.TimeoutError:
            logger.error(f"LLM request timed out after {timeout}s")
            raise

        # 解析响应
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            usage = data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0})
            usage_clean = {
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
            }
        except (KeyError, IndexError) as exc:
            raise ValueError(f"Unexpected LLM API response format: {data}") from exc

        cost = self.estimate_cost(usage_clean["prompt_tokens"], usage_clean["completion_tokens"])

        logger.info(
            f"LLM response received: prompt_tokens={usage_clean['prompt_tokens']}, "
            f"completion_tokens={usage_clean['completion_tokens']}, cost={cost:.4f} CNY"
        )

        return LLMResponse(content=content, usage=usage_clean, cost=cost)

    async def analyze_task(self, task_description: str, stage_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """专门用于分析任务，返回结构化的执行计划。

        内部封装了一个专门用于任务分析的 system prompt，引导模型返回 JSON
        格式的执行计划。

        Args:
            task_description: 用户的自然语言任务描述。
            stage_info: 阶段上下文信息，例如 ``{"stage": "zhihu", "url": "https://www.zhihu.com"}``。

        Returns:
            解析后的 JSON 字典，包含 ``task_summary``、``steps``、
            ``expected_duration``、``risk_points`` 等字段。

        Raises:
            ValueError: 当 LLM 返回的内容不是合法 JSON 时抛出。
        """
        system_prompt = (
            "你是一个专业的任务分析器，负责将用户的自然语言指令分解为可执行的操作步骤。"
            "你必须以JSON格式返回执行计划，不要包含任何其他文字。"
            "JSON格式包含以下字段：\n"
            "- task_summary: 任务摘要\n"
            "- steps: 步骤列表，每个步骤包含 action, target, selector, value, timeout, retry\n"
            "- expected_duration: 预计耗时（秒）\n"
            "- risk_points: 风险点列表\n\n"
            "action类型说明：\n"
            "- navigate: 导航到某个URL\n"
            "- click: 点击某个元素\n"
            "- input: 在输入框中输入内容\n"
            "- scroll: 滚动页面\n"
            "- wait: 等待某个条件\n"
            "- hotkey: 按下快捷键\n"
            "- screenshot: 截图用于视觉分析\n"
            "- upload: 上传文件\n"
            "selector字段优先使用CSS选择器格式，如 #id、.class、tag[attr='value']。"
        )

        user_content = f"任务描述：{task_description}"
        if stage_info:
            user_content += f"\n阶段信息：{json.dumps(stage_info, ensure_ascii=False)}"

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        response = await self.chat(messages, temperature=0.3, timeout=90)

        # 尝试解析 JSON
        try:
            plan = json.loads(response.content)
            logger.info(f"Task analysis completed: {plan.get('task_summary', 'N/A')}")
            return plan
        except json.JSONDecodeError as exc:
            logger.error(f"Failed to parse task analysis JSON: {response.content[:500]}")
            # 尝试从 Markdown 代码块中提取 JSON
            content = response.content
            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            elif "```" in content:
                content = content.split("```")[1].split("```")[0].strip()
            try:
                plan = json.loads(content)
                return plan
            except json.JSONDecodeError:
                raise ValueError(
                    f"LLM returned invalid JSON for task analysis: {exc}"
                ) from exc

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        """根据当前模型估算 LLM 调用费用。

        如果模型不在定价表中，则使用 deepseek-chat 的默认价格作为回退。

        Args:
            input_tokens: 输入 Token 数量。
            output_tokens: 输出 Token 数量。

        Returns:
            估算费用（人民币元）。
        """
        input_price, output_price = _PRICING_TABLE.get(
            self.model, (0.001, 0.002)
        )
        cost = (input_tokens / 1000) * input_price + (output_tokens / 1000) * output_price
        return round(cost, 6)

    async def close(self) -> None:
        """关闭底层 HTTP 会话，释放连接资源。"""
        if self._session and not self._session.closed:
            await self._session.close()
            logger.info("LLMClient session closed")

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()
