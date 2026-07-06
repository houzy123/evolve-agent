"""全局配置管理 - 使用pydantic-settings

支持从环境变量、.env文件、代码中加载配置。
环境变量前缀: AI_AGENT_

示例:
    AI_AGENT_LLM_API_KEY=sk-xxx
    AI_AGENT_LLM_MODEL=deepseek-chat
    AI_AGENT_HEADLESS=false
"""
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    """AI Desktop Agent 全局配置"""

    model_config = SettingsConfigDict(
        env_prefix="AI_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # LLM配置
    llm_api_key: str = Field(default="", description="LLM API密钥")
    llm_base_url: str = Field(default="https://api.deepseek.com", description="LLM API基础地址")
    llm_model: str = Field(default="deepseek-chat", description="模型名称")

    # 浏览器配置
    headless: bool = Field(default=False, description="无头模式")
    slow_mo: int = Field(default=100, description="操作延迟(ms)")
    viewport_width: int = Field(default=1920, description="浏览器视窗宽度")
    viewport_height: int = Field(default=1080, description="浏览器视窗高度")

    # 操作手册配置
    playbook_dir: str = Field(default="./playbooks", description="操作手册存储目录")

    # 性能配置
    max_retry: int = Field(default=3, description="最大重试次数")
    step_timeout: int = Field(default=15, description="步骤超时(秒)")
    screenshot_on_error: bool = Field(default=True, description="出错时截图")

    # 知乎配置
    zhihu_username: str = Field(default="", description="知乎用户名")
    zhihu_password: str = Field(default="", description="知乎密码")
    zhihu_session_file: str = Field(default="./playbooks/zhihu/session.json", description="知乎session保存路径")

    # 图像生成配置
    image_api_key: str = Field(default="", description="文生图API密钥")
    image_api_base: str = Field(default="https://open.bigmodel.cn/api/paas/v4", description="文生图API地址")

    # Agent配置
    agent_enabled: bool = Field(default=True, description="是否启用Agent增强")
    agent_primary: str = Field(default="ui-tars", description="主Agent: ui-tars / opencode / hermes")
    agent_fallback_llm: bool = Field(default=True, description="Agent不可用时是否降级到LLM")
    uitars_mode: str = Field(default="http", description="UITars模式: sdk 或 http")
    uitars_http_base_url: str = Field(default="http://localhost:8000/v1", description="UITars HTTP基础地址")
    uitars_http_model: str = Field(default="ui-tars-1.5-7b", description="UITars HTTP模型")
    uitars_sdk_model: str = Field(default="ui-tars-1.5-7b", description="UITars SDK模型")
    uitars_api_key: str = Field(default="", description="UITars API密钥")

    # 输出配置
    output_dir: str = Field(default="./output", description="输出目录")
    screenshot_dir: str = Field(default="./output/screenshots", description="截图保存目录")
    error_screenshot_dir: str = Field(default="./output/errors", description="错误截图目录")

    def to_dict(self) -> dict:
        """导出为字典"""
        return self.model_dump()

    @property
    def viewport(self) -> dict:
        """视窗尺寸字典"""
        return {"width": self.viewport_width, "height": self.viewport_height}


def load_config(**overrides) -> Config:
    """加载配置，支持代码中覆盖（None值不覆盖默认值）"""
    config = Config()
    for key, value in overrides.items():
        if value is not None and hasattr(config, key):
            setattr(config, key, value)
    return config
