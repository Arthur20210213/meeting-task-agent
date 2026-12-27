#!/usr/bin/env python3
"""任务改期与依赖顺延功能的自动测试（验收标准与反例验证）。

用法（在项目根目录执行）：
    python tests/run_tests.py

特点：
  - 全部为确定性断言，不调用 LLM，跑一次约 1 秒；
  - 覆盖冲突顺延、同日改期、同名追问、取消、写入失败五个核心用例，外加防重、无冲突反例与确认分支；
  - 退出码 0 = 全部通过，非 0 = 有用例失败（可直接做提交前检查）。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from agents.office.office_agent import OfficeAgent  # noqa: E402
from agents.office.task_planner import plan_reschedule, propose  # noqa: E402
from main import baseline_table  # noqa: E402
from tools.task_store import AmbiguousTaskError, TaskStore  # noqa: E402
from tools.workday import next_workday  # noqa: E402

PASSED = 0
FAILED = 0


def check(name: str, cond: bool, detail: str = "") -> None:
	"""记录一次断言结果。"""
	global PASSED, FAILED
	if cond:
		PASSED += 1
		print(f"  ✅ {name}")
	else:
		FAILED += 1
		print(f"  ❌ {name}  {detail}")


_STORE_SEQ = 0


def make_store(tmp: Path) -> TaskStore:
	"""每个用例拿一个全新的空任务表（互不干扰）。"""
	global _STORE_SEQ
	_STORE_SEQ += 1
	return TaskStore(tmp / f"case{_STORE_SEQ}" / "task_table.json")


def seed_meeting(store: TaskStore) -> None:
	"""写入软件版本基线任务表（A01→A02→A03 依赖链 + 独立任务 A04，不记录推进会纪要指纹）。"""
	store.save(baseline_table())


def test_fields(tmp: Path) -> None:
	print("\n[1] 基线任务字段与依赖关系")
	store = make_store(tmp)
	seed_meeting(store)
	table = store.load()
	check("任务数为 4", len(table.tasks) == 4, f"实际 {len(table.tasks)}")
	check("编号顺次 A01/A02/A03/A04", [t.task_id for t in table.tasks] == ["A01", "A02", "A03", "A04"])
	a02 = table.find("A02")
	check("A02 依赖 A01（开发联调依赖需求冻结）", a02 is not None and a02.depends_on == ["A01"], str(a02))
	a03 = table.find("A03")
	check("A03 依赖 A02（回归测试依赖开发联调）", a03 is not None and a03.depends_on == ["A02"], str(a03))
	check("日期解析正确", table.find("A01").due == date(2026, 12, 23))


def test_case1_reschedule_conflict(tmp: Path) -> None:
	print("\n[2] 用例 1：需求冻结周三改到周五 → 开发联调移至下周一，回归测试链式顺延")
	store = make_store(tmp)
	seed_meeting(store)
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 25))
	check("识别到依赖冲突", plan.conflict_detected)
	by_id = {c.task_id: c for c in plan.changes}
	check("A01 改为 2026-12-25", by_id["A01"].new_due == date(2026, 12, 25))
	check("A02 建议移到 2026-12-28（下周一）", by_id["A02"].new_due == date(2026, 12, 28),
	      f"实际 {by_id['A02'].new_due}")
	check("A03 被 A02 链式顺延到 2026-12-29（周二）", by_id["A03"].new_due == date(2026, 12, 29),
	      f"实际 {by_id['A03'].new_due}")
	check("A04 无依赖不受影响（变更共 3 条）", "A04" not in by_id and len(plan.changes) == 3)


def test_case2_same_day(tmp: Path) -> None:
	print("\n[3] 用例 2：需求冻结改到与联调同日（12-24） → 识别冲突")
	store = make_store(tmp)
	seed_meeting(store)
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 24))  # 与 A02 原日期同一天
	check("同日改期识别为冲突", plan.conflict_detected)
	by_id = {c.task_id: c for c in plan.changes}
	check("A02 顺延到 2026-12-25", by_id["A02"].new_due == date(2026, 12, 25), str(by_id["A02"].new_due))


def test_case3_same_name(tmp: Path) -> None:
	print("\n[4] 用例 3：同名任务有两条 → 追问任务编号，不覆盖记录")
	store = make_store(tmp)
	minutes = (Path(__file__).resolve().parent.parent / "data" / "test_minutes_two_same_name.txt").read_text(encoding="utf-8")
	store.add_from_minutes(minutes, [
		{"name": "联调环境修复", "owner": "郑凯", "due": "2026-12-24", "depends_on_names": []},
		{"name": "联调环境修复", "owner": "高翔", "due": "2026-12-25", "depends_on_names": []},
	])
	before = store.load().model_dump_json()

	raised = None
	try:
		store.find_by_name_or_raise("联调环境修复")
	except AmbiguousTaskError as e:
		raised = str(e)
	check("按名称查询抛出 AmbiguousTaskError", raised is not None, "未抛出")
	check("提示信息包含两个编号", raised is not None and "A01" in raised and "A02" in raised, str(raised))
	check("任务表未被改动（无错误覆盖）", store.load().model_dump_json() == before)


def test_case4_cancel(tmp: Path) -> None:
	print("\n[5] 用例 4：用户取消改期 → 所有日期保持不变")
	store = make_store(tmp)
	seed_meeting(store)
	before = store.load().model_dump_json()
	agent = OfficeAgent(None, None, None, store, memory=None, confirmer=lambda detail: False)
	result = agent._tool_confirm_reschedule("A01", "2026-12-25")
	check("返回取消说明", "取消" in result, result)
	check("A01 保持 2026-12-23", store.load().find("A01").due == date(2026, 12, 23))
	check("A02 保持 2026-12-24", store.load().find("A02").due == date(2026, 12, 24))
	check("任务表整体未变", store.load().model_dump_json() == before)


def test_case5_write_failure(tmp: Path) -> None:
	print("\n[6] 用例 5：写入失败 → 报告失败，不留下部分更新")
	store = make_store(tmp)
	seed_meeting(store)
	# 真实写入失败：把任务表文件设成只读，load 能读、写入时 os.replace 会被系统拒绝
	store._path.chmod(0o444)
	before_bytes = store._path.read_bytes()

	agent = OfficeAgent(None, None, None, store, memory=None, confirmer=lambda detail: True)
	result = agent._tool_confirm_reschedule("A01", "2026-12-25")
	store._path.chmod(0o666)  # 恢复可写，便于清理
	check("返回写入失败说明", "写入失败" in result, result)
	check("原任务表文件一个字节都没变", store._path.read_bytes() == before_bytes)
	check("A01/A02 无部分更新", store.load().find("A01").due == date(2026, 12, 23)
	      and store.load().find("A02").due == date(2026, 12, 24))


def test_no_conflict_unchanged(tmp: Path) -> None:
	print("\n[7] 反例：下游日期晚于上游新日期 → 原日期不变")
	check("propose(周三, 下周三) 返回原日期",
	      propose(date(2026, 12, 23), date(2026, 12, 30)) == date(2026, 12, 30))
	store = make_store(tmp)
	seed_meeting(store)
	# 只把 A01 从周三提前到周二（2026-12-22），早于 A02 的 2026-12-24，不触发顺延
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 22))
	check("无冲突时 conflict_detected=False", not plan.conflict_detected)
	check("只有目标任务一条变更", len(plan.changes) == 1, str(len(plan.changes)))
	check("A02 保持原日期", plan.changes[0].task_id == "A01")


def test_dedup_minutes(tmp: Path) -> None:
	print("\n[8] 防重标准：同一份纪要输入两次，只保留对应记录")
	store = make_store(tmp)
	text = (Path(__file__).resolve().parent.parent / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
	extracted = [{"name": "灰度发布观察", "owner": "高翔", "due": "2026-12-30", "depends_on_names": []}]
	_, added1, is_new1 = store.add_from_minutes(text, extracted)
	_, added2, is_new2 = store.add_from_minutes(text, extracted)  # 同一份纪要再来一次
	check("第一次入库成功", is_new1 and added1 == ["A01"])
	check("第二次防重跳过", (not is_new2) and added2 == [], f"{is_new2=} {added2=}")
	check("任务表仍只有一条记录", len(store.load().tasks) == 1)


def test_confirm_happy_path(tmp: Path) -> None:
	print("\n[9] 确认分支：确认后保存并回读核对")
	store = make_store(tmp)
	seed_meeting(store)
	agent = OfficeAgent(None, None, None, store, memory=None, confirmer=lambda detail: True)
	result = agent._tool_confirm_reschedule("A01", "2026-12-25")
	check("返回保存并回读说明", "已保存并回读核对" in result, result)
	check("回读 A01=2026-12-25", store.load().find("A01").due == date(2026, 12, 25))
	check("回读 A02=2026-12-28", store.load().find("A02").due == date(2026, 12, 28))
	check("回读 A03=2026-12-29（链式顺延）", store.load().find("A03").due == date(2026, 12, 29))
	# 回读结果里带上当前期限快照，便于报告引用
	snapshot = json.loads(result[result.index("{"):])
	check("返回快照含 A02 新日期", snapshot.get("A02") == "2026-12-28", str(snapshot))


def test_next_workday() -> None:
	print("\n[10] 工作日工具：周五的下一工作日是下周一")
	check("next_workday(2026-12-25 周五) = 2026-12-28 周一", next_workday(date(2026, 12, 25)) == date(2026, 12, 28))
	check("next_workday(2026-12-23 周三) = 2026-12-24 周四", next_workday(date(2026, 12, 23)) == date(2026, 12, 24))


def main() -> None:
	tmp = Path(tempfile.mkdtemp(prefix="meetingtask_test_"))
	try:
		test_fields(tmp)
		test_case1_reschedule_conflict(tmp)
		test_case2_same_day(tmp)
		test_case3_same_name(tmp)
		test_case4_cancel(tmp)
		test_case5_write_failure(tmp)
		test_no_conflict_unchanged(tmp)
		test_dedup_minutes(tmp)
		test_confirm_happy_path(tmp)
		test_next_workday()
	finally:
		shutil.rmtree(tmp, ignore_errors=True)

	print("\n" + "=" * 50)
	print(f"自动断言: 通过 {PASSED} 项，失败 {FAILED} 项")
	print("=" * 50)
	sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
	main()
