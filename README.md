# AI Desktop Agent

通过"操作手册"（领域知识）优化通用Agent操控电脑桌面的效率。

## 项目结构

```
ai-desktop-agent/
├── core/              # 核心框架
│   ├── agent.py       # 主Agent类
│   ├── llm.py         # LLM API封装
│   ├── task_analyzer.py   # 任务分析器
│   ├── playbook.py    # 操作手册管理
│   ├── vision.py      # 视觉感知
│   ├── executor.py    # 执行器
│   ├── recovery.py    # 错误恢复
│   ├── metrics.py     # 指标追踪
│   └── memory.py      # 记忆存储
├── stages/            # 各阶段实现
│   └── zhihu.py       # 一阶段：知乎
├── utils/             # 工具模块
│   ├── browser.py     # 浏览器封装
│   └── image.py       # 图像处理
├── config/            # 配置管理
│   └── settings.py
├── playbooks/         # 操作手册存储
├── main.py            # 入口脚本
├── requirements.txt   # 依赖
└── .env.example       # 环境变量示例
```

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. 配置环境变量

```bash
cp .env.example .env
# 编辑 .env 文件，填入你的API密钥
```

### 3. 运行知乎任务（一阶段）

```bash
# 登录知乎
python main.py --stage zhihu --task "登录知乎"

# 写文章并发布（自动生成配图）
python main.py --stage zhihu --task "写一篇关于AI的文章并发布"

# 完整任务：写文章+发布+搜索+评论+点赞+收藏
python main.py --stage zhihu --task "写一篇关于AI的文章并配图发布，然后搜索这篇文章并评论点赞收藏"

# 无头模式（不显示浏览器）
python main.py --stage zhihu --task "写一篇文章" --headless
```

## 技术架构

- **核心设计**: 操作手册驱动的Memory-Augmented Agent
- **一阶段**: Playwright + LLM规划 + 文生图
- **二阶段**: uiautomation + PyAutoGUI（开发中）
- **三阶段**: uiautomation + OCR（开发中）

## 评价指标

系统自动追踪：速度（秒）、Token消耗、稳定性（%）、扩展性
