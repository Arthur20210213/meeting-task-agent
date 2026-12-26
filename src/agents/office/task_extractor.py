"""纪要任务提取器 — 用 LLM 从会议纪要中提取任务（感知环节）。

职责（老师案例 4.2 步骤 01"提取任务"）：
  从纪要文本中识别 负责人、任务、期限、依赖，交给 TaskStore 入库分配编号。
  业务规则（老师 3.5）：只提取"会议决议"，讨论意见不算任务。

输出用 Pydantic 做结构化校验：模型给的 JSON 字段不对就报错，
而不是把错误数据悄悄写进任务表。
"""

from __future__ import annotations

import json

from json_repair import repair_json
from pydantic import BaseModel, Field

from inherit.llm.client import LLMClient
from inherit.prompt.prompt_manager import PromptManager


class ExtractedTask(BaseModel):
	"""一条提取出的任务（入库前的形态，编号由 TaskStore 分配）。"""

	name: str = Field(description="任务名称")
	owner: str = Field(description="负责人")
	due: str = Field(description="截止日期，格式 YYYY-MM-DD")
	depends_on_names: list[str] = Field(
		default_factory=list,
		description="依赖的任务名称列表（如审校依赖初稿）",
	)


class ExtractResult(BaseModel):
	"""提取结果：任务列表 + 来源说明。"""

	tasks: list[ExtractedTask] = Field(default_factory=list)


class TaskExtractor:
	"""会议纪要任务提取器。"""


	def __init__(self, llm: LLMClient, pm: PromptManager) -> None:
		self._llm = llm
		self._pm = pm


	def extract(self, minutes_text: str) -> ExtractResult:
		"""把纪要文本交给 LLM 提取任务清单，返回结构化结果。

		Args:
			minutes_text: 会议纪要原文。
		"""
		system = self._pm.render("agents/office/task_extractor/system.j2")
		user = self._pm.render("agents/office/task_extractor/extract.j2", minutes=minutes_text)
		messages = [
			{"role": "system", "content": system},
			{"role": "user", "content": user},
		]
		content = self._llm.chat(messages)
		# 模型输出可能带多余文字或轻微格式错误，repair_json 先修复再校验
		data = json.loads(repair_json(content))
		if isinstance(data, dict) and "tasks" in data:
			data = data["tasks"]
		return ExtractResult(tasks=[ExtractedTask.model_validate(t) for t in data])
