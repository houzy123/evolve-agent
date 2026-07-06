"""Agent驱动的任务规划器 (Cognitive Planner)

职责：当没有匹配的Playbook时，调用Agent看屏幕，规划操作步骤。

工作流程：
1. 接收用户任务描述
2. Agent看当前屏幕截图，理解当前页面状态
3. Agent分解任务为操作步骤序列
4. 转换为Playbook格式
5. 保存到PlaybookManager供后续Turbo回放

与之前LLM文本规划的区别：
- LLM规划：纯文本推理，不了解屏幕实际状态
- Agent规划：视觉+推理，基于实际屏幕内容规划

使用示例：
    planner = CognitivePlanner(agent_manager)
    playbook = await planner.plan_task(
        goal="在知乎写一篇文章",
        screenshot=screenshot_bytes,
        stage="zhihu"
    )
    # playbook 可直接用于Turbo回放
"""

import re
import json
import asyncio
from typing import Dict, Any, List, Optional
from core.agents.agent_manager import AgentManager


class CognitivePlanner:
    """认知规划器

    当Memory层（Playbook）无法匹配任务时，调用Cognitive层进行规划。
    Agent看屏幕截图，理解页面结构，输出操作步骤序列。
    """

    def __init__(self, agent_manager: AgentManager):
        self.agent_manager = agent_manager

    async def plan_task(self, goal: str, screenshot: bytes, stage: str = "") -> Optional[Dict[str, Any]]:
        """Agent看屏幕并规划任务步骤

        Args:
            goal: 用户目标描述（如"在知乎登录"）
            screenshot: 当前屏幕截图（PNG bytes）
            stage: 阶段标识（zhihu/wps/wechat）

        Returns:
            Playbook字典，可直接用于Turbo回放
            格式: {
                "task": "知乎登录",
                "task_keywords": ["知乎", "登录"],
                "steps": [...],
                "checkpoints": [...]
            }
        """
        if not self.agent_manager or not self.agent_manager.is_available():
            print("[CognitivePlanner] Agent不可用，无法规划")
            return None

        print(f"[CognitivePlanner] Agent正在分析屏幕并规划: {goal}")

        # Step 1: Agent感知屏幕，获取页面描述
        perceive_result = await self.agent_manager.perceive(
            screenshot,
            f"当前任务: {goal}\n请详细描述页面上的所有元素和布局。"
        )

        if perceive_result.get("status") not in ["ok", "success"]:
            print(f"[CognitivePlanner] Agent感知失败: {perceive_result.get('message')}")
            return None

        page_description = perceive_result.get("description", "")
        elements = perceive_result.get("elements", [])
        print(f"[CognitivePlanner] Agent识别到 {len(elements)} 个元素")

        # Step 2: Agent根据页面状态规划步骤
        steps_result = await self.agent_manager.decide_action(
            goal=goal,
            screenshot=screenshot,
            history=[{
                "action": "perceive",
                "result": f"页面描述: {page_description[:200]}"
            }]
        )

        if steps_result.get("status") not in ["ok", "success"]:
            print(f"[CognitivePlanner] Agent规划失败")
            return None

        # Step 3: 解析Agent返回的步骤
        raw_steps = steps_result.get("steps", steps_result.get("actions", []))
        if not raw_steps:
            # 尝试从description解析
            raw_steps = self._parse_steps_from_text(
                steps_result.get("description", steps_result.get("reason", "")),
                elements
            )

        # Step 4: 转换为标准Playbook格式
        playbook = self._convert_to_playbook(goal, raw_steps, stage, elements)

        print(f"[CognitivePlanner] 规划完成: {len(playbook['steps'])} 个步骤")
        return playbook

    def _parse_steps_from_text(self, text: str, elements: List[Dict]) -> List[Dict]:
        """从Agent返回的文本中解析步骤

        Agent可能返回自然语言描述，需要解析为结构化步骤。
        """
        steps = []
        lines = text.strip().split("\n")

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # 尝试匹配 "1. click(按钮名)" 格式
            match = re.match(r"^\d+\.\s*(\w+)\s*\(([^)]*)\)", line)
            if match:
                action = match.group(1).lower()
                target = match.group(2).strip()

                step = {"action": action, "target": target}

                # 根据action类型填充其他字段
                if action == "click":
                    # 从elements中查找匹配的坐标
                    elem = self._find_element(target, elements)
                    if elem:
                        step["selector"] = f"{elem.get('x', 0)},{elem.get('y', 0)}"
                    else:
                        step["selector"] = target  # 用文本作为选择器

                elif action == "type":
                    parts = target.split(",", 1)
                    step["selector"] = parts[0].strip()
                    step["value"] = parts[1].strip() if len(parts) > 1 else ""

                elif action == "wait":
                    step["value"] = target

                elif action == "navigate":
                    step["value"] = target

                steps.append(step)

        # 如果没有解析到步骤，将整个文本作为一个"plan"步骤
        if not steps and text:
            steps.append({
                "action": "plan",
                "target": "Agent规划",
                "value": text,
                "selector": ""
            })

        return steps

    def _find_element(self, target: str, elements: List[Dict]) -> Optional[Dict]:
        """在已识别的元素中查找匹配目标"""
        target_lower = target.lower()
        for elem in elements:
            text = elem.get("text", "").lower()
            elem_type = elem.get("type", "").lower()
            if target_lower in text or target_lower in elem_type:
                return elem
        return None

    def _convert_to_playbook(self, goal: str, raw_steps: List[Dict], stage: str, elements: List[Dict]) -> Dict[str, Any]:
        """将Agent返回的原始步骤转换为标准Playbook格式"""
        steps = []
        checkpoints = []

        for i, raw in enumerate(raw_steps):
            action = raw.get("action", "wait")
            target = raw.get("target", f"步骤{i+1}")
            selector = raw.get("selector", "")
            value = raw.get("value", "")

            step = {
                "action": action,
                "target": target,
                "selector": selector,
                "value": value,
                "timeout": 10,
                "retry": 2
            }

            # 为关键步骤添加checkpoint
            if action in ["navigate", "click"]:
                if action == "navigate":
                    checkpoints.append({
                        "step_index": i,
                        "verify_type": "url_contains",
                        "verify_value": value or target
                    })
                elif action == "click":
                    # 检查点击后是否有页面变化
                    checkpoints.append({
                        "step_index": i,
                        "verify_type": "element_exists",
                        "verify_value": selector or target
                    })

            steps.append(step)

        # 生成关键词
        keywords = re.findall(r"[\u4e00-\u9fff]+", goal)  # 提取中文关键词
        if not keywords:
            keywords = goal.split()[:3]

        playbook = {
            "task": goal,
            "task_keywords": keywords,
            "stage": stage,
            "version": 1,
            "steps": steps,
            "checkpoints": checkpoints,
            "recovery": {},
            "context": {
                "page_description": "",
                "elements_found": len(elements),
                "planned_by": "agent"
            },
            "success_rate": 0.0,
            "execution_count": 0,
            "created_at": "",
            "updated_at": ""
        }

        return playbook
