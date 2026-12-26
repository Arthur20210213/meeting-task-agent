"""任务计划器 — 改期冲突检查与新日期建议（纯程序逻辑，不调用模型）。

职责（老师案例 4.2 步骤 03"检查约束"、4.3"审校日期的计算方法"）：
  - propose(draft, review, next_day)：老师 4.3 的核心函数，签名与示例保持一致
  - plan_reschedule(...)：把单点函数扩展到任务表 —— 找出受牵连的依赖任务，
    逐个给出"保持原日期 / 顺延到下一工作日"的建议

重要边界（老师 4.3 要点 03）：本模块只给出建议，
用户确认之前不修改任务表 —— 写入是 TaskStore.update_dates 的事。
"""

from __future__ import annotations

from datetime import date
from typing import Callable

from pydantic import BaseModel, Field

from models.task import TaskTable
from tools.workday import next_workday


def propose(draft: date, review: date, next_day: Callable[[date], date] = next_workday) -> date:
	"""计算审校任务的建议日期（老师 4.3 示例函数，逻辑未改动）。

	Args:
		draft:   新的初稿日期（date 对象）。
		review:  原审校日期（date 对象）。
		next_day: 工作日工具，默认用本项目的 next_workday。

	Returns:
		审校日期不晚于初稿日期（发生冲突）时，返回初稿后的下一工作日；
		否则保留原审校日期不变。
	"""
	if review <= draft:
		return next_day(draft)
	return review


class DateChange(BaseModel):
	"""一条日期变更建议：哪个任务、从哪天改到哪天、为什么。"""

	task_id: str = Field(description="任务编号")
	name: str = Field(description="任务名称")
	old_due: date = Field(description="原截止日期")
	new_due: date = Field(description="建议的新截止日期")
	reason: str = Field(description="变更原因说明")


class ReschedulePlan(BaseModel):
	"""改期方案：目标任务 + 受牵连的依赖任务，共一组建议变更。

	conflict_detected=True 表示发现了"审校不晚于初稿"这类依赖冲突；
	False 表示只改目标任务，依赖任务全部保持原日期（老师 4.3 的反例测试）。
	"""

	changes: list[DateChange] = Field(default_factory=list)
	conflict_detected: bool = Field(default=False, description="是否发现依赖日期冲突")


def plan_reschedule(table: TaskTable, task_id: str, new_due: date) -> ReschedulePlan:
	"""为目标任务设计改期方案，并检查依赖它的任务是否会日期冲突。

	处理规则（老师案例 4.1 假设）：
	  - 每项任务占一个工作日，审校最早安排在初稿后的下一个工作日；
	  - 若依赖任务（如审校）的日期不晚于目标任务（如初稿）的新日期，
	    则把依赖任务顺延到目标任务新日期的下一工作日；
	  - 依赖任务被顺延后，它的下游任务按同样规则继续检查（防止连锁冲突）。

	Args:
		table:   当前任务表（只读，不修改）。
		task_id: 要改期的任务编号。
		new_due: 新截止日期。

	Returns:
		ReschedulePlan：包含目标任务与受牵连任务的日期变更建议。
	"""
	target = table.find(task_id)
	if target is None:
		raise KeyError(f"任务 {task_id} 不存在")

	changes: list[DateChange] = []
	conflict = False

	# 第一步：目标任务自身的日期变更
	changes.append(DateChange(
		task_id=target.task_id,
		name=target.name,
		old_due=target.due,
		new_due=new_due,
		reason="用户请求改期",
	))

	# 第二步：逐层检查依赖目标任务的任务（审校依赖初稿 → 先查审校）。
	# 用队列把"被顺延任务的下游"继续纳入检查，避免连锁冲突漏检。
	new_dates: dict[str, date] = {target.task_id: new_due}
	queue: list[str] = [target.task_id]
	while queue:
		current_id = queue.pop(0)
		current_new_due = new_dates[current_id]
		for dep in table.dependents_of(current_id):
			# 用 propose 判断：依赖任务日期不晚于上游新日期 → 顺延到下一工作日
			proposed = propose(current_new_due, dep.due)
			if proposed != dep.due:
				conflict = True
				changes.append(DateChange(
					task_id=dep.task_id,
					name=dep.name,
					old_due=dep.due,
					new_due=proposed,
					reason=f"依赖任务 {current_id} 改期后产生日期冲突，顺延到下一工作日",
				))
				new_dates[dep.task_id] = proposed
				queue.append(dep.task_id)  # 它的下游也要继续检查

	return ReschedulePlan(changes=changes, conflict_detected=conflict)
