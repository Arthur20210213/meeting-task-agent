"""工作日计算工具 — 判断和推算工作日。

职责：给智能体提供"下一工作日"的计算能力。
规则：
  - 周一到周五为工作日，周六、周日休息
  - 下游任务最早安排在依赖任务完成后的下一个工作日
"""

from __future__ import annotations

from datetime import date, timedelta


def is_workday(d: date) -> bool:
	"""判断是否工作日：周一到周五为工作日，周末休息。"""
	return d.weekday() < 5


def next_workday(d: date) -> date:
	"""返回 d 之后的下一个工作日（严格晚于 d）。

	例：周五的下一个工作日是下周一。
	"""
	nxt = d + timedelta(days=1)
	while not is_workday(nxt):
		nxt += timedelta(days=1)
	return nxt


def parse_date(text: str) -> date:
	"""把 YYYY-MM-DD 文本解析成 date 对象；格式不对就抛 ValueError。

	这是系统边界（工具入参来自模型生成的 JSON），所以做校验。
	"""
	return date.fromisoformat(text.strip())
