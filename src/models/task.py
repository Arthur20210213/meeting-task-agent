"""任务数据模型 — 用 Pydantic 描述任务记录与任务表。

职责：定义智能体要操作的"任务表"长什么样，全部字段都有类型校验。
（老师案例 4.2 步骤 01：从纪要中识别负责人、任务、期限和依赖，
  为初稿分配 A01、为审校分配 A02，这里就是那两条记录的载体。）
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class TaskRecord(BaseModel):
	"""一条任务记录。

	字段与老师案例 4.2 步骤 01 对应：
	  - task_id:   任务编号（A01、A02……），同名任务靠它区分（用例：同名任务有两条时追问编号）
	  - name:      任务名称（如"项目需求初稿"）
	  - owner:     负责人（如"小林"）
	  - due:       截止日期（date 类型，方便直接比较先后）
	  - depends_on: 依赖的任务编号列表（如审校依赖初稿 → ["A01"]）
	"""

	task_id: str = Field(description="任务编号，如 A01")
	name: str = Field(description="任务名称")
	owner: str = Field(description="负责人")
	due: date = Field(description="截止日期（YYYY-MM-DD）")
	depends_on: list[str] = Field(default_factory=list, description="依赖的任务编号列表")


class TaskTable(BaseModel):
	"""任务表 — 全部任务记录 + 防重指纹。

	两个职责：
	  1. 持久化任务清单（存成 JSON 文件，工具读写的都是它）
	  2. minutes_digests 记录已入库会议纪要的内容指纹，
	     保证"同一条通知/纪要输入两次，清单中只保留一条对应记录"
	     （老师 2.2 选题示例的验收标准）。
	"""

	tasks: list[TaskRecord] = Field(default_factory=list)
	minutes_digests: list[str] = Field(
		default_factory=list,
		description="已入库纪要的内容指纹（防止同一份纪要重复入库）",
	)

	def find(self, task_id: str) -> TaskRecord | None:
		"""按任务编号精确查找。"""
		for t in self.tasks:
			if t.task_id == task_id:
				return t
		return None

	def find_by_name(self, name: str) -> list[TaskRecord]:
		"""按任务名称查找，可能返回多条（同名任务场景）。"""
		return [t for t in self.tasks if t.name == name]

	def dependents_of(self, task_id: str) -> list[TaskRecord]:
		"""找出直接依赖指定任务的任务（如依赖初稿的审校）。"""
		return [t for t in self.tasks if task_id in t.depends_on]
