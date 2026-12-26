"""任务表存取工具 — 任务表的唯一读写入口。

职责（对应老师案例 4.2 的"查询状态 / 保存 / 回读"三步）：
  1. load / save：JSON 文件持久化
  2. add_from_minutes：纪要提取结果入库，自动分配编号 A01、A02……，
     并按内容指纹防重（同一份纪要输入两次只留一份记录）
  3. update_dates：原子化改期写入 —— 要么全部更新成功，要么一个都不写，
     保证"写入失败不留下部分更新"（老师 4.5 用例 5）
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path

from models.task import TaskRecord, TaskTable


class AmbiguousTaskError(Exception):
	"""同名任务有多条、无法唯一确定时抛出，提示调用方追问任务编号。"""


class TaskStore:
	"""任务表存储：一个 JSON 文件 + 一组读写方法。"""


	def __init__(self, store_path: Path) -> None:
		"""
		Args:
			store_path: 任务表 JSON 文件路径（如 data/task_table.json）。
		"""
		self._path = Path(store_path)


	def load(self) -> TaskTable:
		"""读取任务表；文件不存在时返回空表。"""
		if not self._path.exists():
			return TaskTable()
		raw = json.loads(self._path.read_text(encoding="utf-8"))
		return TaskTable.model_validate(raw)


	def save(self, table: TaskTable) -> None:
		"""原子化保存：先写临时文件，成功后整体替换。

		这样中途失败（磁盘满、路径非法）不会破坏原文件，
		更不会出现"只写了一半"的部分更新。
		"""
		self._path.parent.mkdir(parents=True, exist_ok=True)
		tmp = self._path.with_suffix(".json.tmp")
		payload = table.model_dump_json(indent=2)
		tmp.write_text(payload, encoding="utf-8")
		os.replace(tmp, self._path)  # 原子替换：要么整体成功要么维持原状


	# ---- 纪要入库 ----

	@staticmethod
	def digest(text: str) -> str:
		"""会议纪要内容指纹：去掉首尾空白后取 SHA-256 前 16 位。

		用于"同一条通知输入两次，清单中只保留一条对应记录"的防重判断。
		"""
		return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


	def add_from_minutes(
			self,
			minutes_text: str,
			extracted: list[dict],
	) -> tuple[TaskTable, list[str], bool]:
		"""把提取出的任务写入任务表。

		Args:
			minutes_text: 纪要原文（用于计算防重指纹）。
			extracted: 提取结果，每项形如
			           {"name": ..., "owner": ..., "due": "2026-12-23", "depends_on_names": [...]}

		Returns:
			(任务表, 新增的任务编号列表, 本次是否真的新增)：
			同一份纪要重复入库时返回 (任务表, [], False)，不产生重复记录。
		"""
		table = self.load()
		d = self.digest(minutes_text)
		if d in table.minutes_digests:
			return table, [], False  # 已入库过：验收标准要求只留一条记录

		# 依赖字段在提取阶段只知道"依赖哪个任务名"，入库时统一换算成任务编号
		name_to_id: dict[str, str] = {t.name: t.task_id for t in table.tasks}
		added: list[str] = []
		for item in extracted:
			task_id = f"A{len(table.tasks) + 1:02d}"  # A01、A02……顺次分配（表尾追加即当前条数+1）
			deps: list[str] = []
			for dep_name in item.get("depends_on_names", []):
				if dep_name in name_to_id:
					deps.append(name_to_id[dep_name])
				elif dep_name in [x["name"] for x in extracted]:
					# 依赖的是本批里的新任务：编号还没分配完，先登记名字稍后换算
					deps.append(f"@name:{dep_name}")
				# 找不到的依赖名直接忽略，不让整个入库失败
			record = TaskRecord(
				task_id=task_id,
				name=item["name"],
				owner=item["owner"],
				due=date.fromisoformat(item["due"]),
				depends_on=deps,
			)
			name_to_id[record.name] = task_id
			added.append(task_id)
			table.tasks.append(record)

		# 把 @name: 占位换算成本批任务的真实编号
		for t in table.tasks:
			t.depends_on = [name_to_id.get(x[6:], x) if x.startswith("@name:") else x for x in t.depends_on]

		table.minutes_digests.append(d)
		self.save(table)
		return table, added, True


	# ---- 改期写入 ----

	def update_dates(self, changes: list[dict]) -> TaskTable:
		"""按变更清单更新多个任务的截止日期（一次写盘，全部成功或全部不变）。

		Args:
			changes: 每项形如 {"task_id": "A01", "new_due": "2026-12-25"}。

		Returns:
			更新后的任务表（已回读自文件）。

		Raises:
			找不到任务编号时抛 KeyError（调用方负责提示用户）。
		"""
		table = self.load()
		for c in changes:
			rec = table.find(c["task_id"])
			if rec is None:
				raise KeyError(f"任务 {c['task_id']} 不存在")
			rec.due = date.fromisoformat(c["new_due"])
		self.save(table)  # 原子保存：中途抛异常时原文件不受影响
		return self.load()  # 回读核对：确认文件里存的确实是新值


	def find_by_name_or_raise(self, name: str) -> TaskRecord:
		"""按名称找唯一任务；同名多条时抛 AmbiguousTaskError 让智能体追问编号。"""
		matches = self.load().find_by_name(name)
		if len(matches) == 0:
			raise KeyError(f"没有找到名为「{name}」的任务")
		if len(matches) > 1:
			ids = "、".join(t.task_id for t in matches)
			raise AmbiguousTaskError(f"同名任务有 {len(matches)} 条（{ids}），请告诉我任务编号")
		return matches[0]
