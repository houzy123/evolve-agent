"""Stage模块

各平台自动化Stage实现:
    - zhihu: 知乎Stage（写文章、评论、点赞等）
    - wps: WPS Stage（创建文档、编辑内容、格式化、保存导出等）
    - wechat: 微信Stage（搜索联系人、发送消息、发文件、创建群聊等）
"""

from stages.zhihu import ZhihuStage, Article
from stages.wps import WPSStage, WPSDocument, WPSResult
from stages.wechat import WeChatStage, ChatMessage, SendResult

__all__ = [
    "ZhihuStage", "Article",
    "WPSStage", "WPSDocument", "WPSResult",
    "WeChatStage", "ChatMessage", "SendResult",
]
