"""Stage模块

各平台自动化Stage实现:
    - zhihu: 知乎Stage（写文章、评论、点赞等）
    - wps: WPS Stage（预留）
    - wechat: 微信Stage（预留）
"""

from stages.zhihu import ZhihuStage, Article

__all__ = ["ZhihuStage", "Article"]
