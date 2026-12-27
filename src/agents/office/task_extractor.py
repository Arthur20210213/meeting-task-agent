"""会议纪要分拣器 — 用 LLM 把一篇推进会纪要分拣成「改期事项」与「新任务」（感知环节）。

职责：
  - reschedule：调整任务表中已有任务的截止日期（后续交给 OfficeAgent 走工具循环与确认门）
  - new：本次新交办、任务表中没有的任务（后续交给 TaskStore 入库并记录防重指纹）
  - 讨论意见、待议事项不输出，不进入任务表

输出用 Pydantic 做结构化校验，日期字段必须是合法的 YYYY-MM-DD。
"""

from __future__ import annotations

import json
from datetime import date

from json_repair import repair_json
from pydantic import BaseModel, Field

from inherit.llm.client import LLMClient
from inherit.prompt.prompt_manager import PromptManager
from models.task import TaskRecord


class MinutesItem(BaseModel):
	"""一条分拣结果：reschedule（已有任务改期）或 new（新布置任务）。"""

	kind: str = Field(description="reschedule 或 new")
	name: str = Field(description="任务名称（改期时为任务表中的准确名称）")
	owner: str = Field(default="", description="负责人")
	due: str = Field(description="目标截止日期，YYYY-MM-DD")
	depends_on_names: list[str] = Field(default_factory=list, description="新任务依赖的任务名称列表")
	target_id: str = Field(default="", description="改期对象的任务编号（如 A01），新任务留空")


class TaskExtractor:
	"""推进会纪要分拣器。"""

	def __init__(self, llm: LLMClient, pm: PromptManager) -> None:
		self._llm = llm
		self._pm = pm

	def classify(
			self,
			minutes_text: str,
			existing_tasks: list[TaskRecord],
			today: date,
	) -> list[MinutesItem]:
		"""结合当前任务表分拣整篇纪要，返回改期项与新任务项（已过滤讨论意见）。"""
		system = self._pm.render("agents/office/task_extractor/system.j2")
		existing_json = json.dumps(
			[{"task_id": t.task_id, "name": t.name, "owner": t.owner, "due": t.due.isoformat()} for t in existing_tasks],
			ensure_ascii=False,
		)
		user = self._pm.render(
			"agents/office/task_extractor/extract.j2",
			minutes=minutes_text, today=today.isoformat(), existing_json=existing_json,
		)
		content = self._llm.chat([
			{"role": "system", "content": system},
			{"role": "user", "content": user},
		])
		# 模型输出可能带多余文字或轻微格式错误，repair_json 先修复再校验
		data = json.loads(repair_json(content))
		if isinstance(data, dict):
			data = data.get("items") or data.get("tasks") or []
		items: list[MinutesItem] = []
		for raw in data:
			item = MinutesItem.model_validate(raw)
			if item.kind not in ("reschedule", "new"):
				continue
			date.fromisoformat(item.due)  # 模型入参边界校验：非法日期直接报错，不悄悄入库
			items.append(item)
		return items
