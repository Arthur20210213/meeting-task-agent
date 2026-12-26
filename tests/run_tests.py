#!/usr/bin/env python3
"""任务改期功能的自动测试（老师 4.5 测试用例表 + 2.2 验收标准）。

用法（在项目根目录执行）：
    python tests/run_tests.py

特点：
  - 全部为确定性断言，不调用 LLM，跑一次约 1 秒；
  - 覆盖老师 4.5 的五个测试用例，外加防重、同名追问、"审校晚于初稿不变"反例；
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
	"""把示例纪要的提取结果写入任务表（提取环节由 LLM 完成，测试注入确定数据）。"""
	minutes = Path(__file__).resolve().parent.parent / "data" / "sample_meeting.txt"
	text = minutes.read_text(encoding="utf-8")
	extracted = [
		{"name": "项目需求初稿", "owner": "小林", "due": "2026-12-23", "depends_on_names": []},
		{"name": "初稿审校", "owner": "小周", "due": "2026-12-24", "depends_on_names": ["项目需求初稿"]},
		{"name": "测试环境准备", "owner": "小吴", "due": "2026-12-25", "depends_on_names": []},
	]
	store.add_from_minutes(text, extracted)


def test_fields(tmp: Path) -> None:
	print("\n[1] 入库字段与编号分配")
	store = make_store(tmp)
	seed_meeting(store)
	table = store.load()
	check("任务数为 3", len(table.tasks) == 3, f"实际 {len(table.tasks)}")
	check("编号顺次 A01/A02/A03", [t.task_id for t in table.tasks] == ["A01", "A02", "A03"])
	a02 = table.find("A02")
	check("A02 依赖 A01（审校依赖初稿）", a02 is not None and a02.depends_on == ["A01"], str(a02))
	check("日期解析正确", table.find("A01").due == date(2026, 12, 23))


def test_case1_reschedule_conflict(tmp: Path) -> None:
	print("\n[2] 老师 4.5 用例 1：周三初稿改到周五 → 建议审校移至下周一")
	store = make_store(tmp)
	seed_meeting(store)
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 25))
	check("识别到依赖冲突", plan.conflict_detected)
	by_id = {c.task_id: c for c in plan.changes}
	check("A01 改为 2026-12-25", by_id["A01"].new_due == date(2026, 12, 25))
	check("A02 建议移到 2026-12-28（下周一）", by_id["A02"].new_due == date(2026, 12, 28),
	      f"实际 {by_id['A02'].new_due}")


def test_case2_same_day(tmp: Path) -> None:
	print("\n[3] 老师 4.5 用例 2：初稿与审校改为同一天 → 识别冲突")
	store = make_store(tmp)
	seed_meeting(store)
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 24))  # 与 A02 原日期同一天
	check("同日改期识别为冲突", plan.conflict_detected)
	by_id = {c.task_id: c for c in plan.changes}
	check("A02 顺延到 2026-12-25", by_id["A02"].new_due == date(2026, 12, 25), str(by_id["A02"].new_due))


def test_case3_same_name(tmp: Path) -> None:
	print("\n[4] 老师 4.5 用例 3：同名任务有两条 → 追问任务编号，不覆盖记录")
	store = make_store(tmp)
	minutes = (Path(__file__).resolve().parent.parent / "data" / "test_minutes_two_same_name.txt").read_text(encoding="utf-8")
	store.add_from_minutes(minutes, [
		{"name": "接口文档更新", "owner": "小郑", "due": "2026-12-24", "depends_on_names": []},
		{"name": "接口文档更新", "owner": "小王", "due": "2026-12-25", "depends_on_names": []},
	])
	before = store.load().model_dump_json()

	raised = None
	try:
		store.find_by_name_or_raise("接口文档更新")
	except AmbiguousTaskError as e:
		raised = str(e)
	check("按名称查询抛出 AmbiguousTaskError", raised is not None, "未抛出")
	check("提示信息包含两个编号", raised is not None and "A01" in raised and "A02" in raised, str(raised))
	check("任务表未被改动（无错误覆盖）", store.load().model_dump_json() == before)


def test_case4_cancel(tmp: Path) -> None:
	print("\n[5] 老师 4.5 用例 4：用户取消改期 → 两项日期保持不变")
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
	print("\n[6] 老师 4.5 用例 5：写入失败 → 报告失败，不留下部分更新")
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
	print("\n[7] 老师 4.3 反例：审校晚于初稿新日期 → 原日期不变")
	check("propose(周三, 下周三) 返回原日期",
	      propose(date(2026, 12, 23), date(2026, 12, 30)) == date(2026, 12, 30))
	store = make_store(tmp)
	seed_meeting(store)
	# 只把 A01 从周三挪到周四（2026-12-24 前一天 2026-12-23 → 2026-12-22? 这里用 12-22 周二）
	plan = plan_reschedule(store.load(), "A01", date(2026, 12, 22))
	check("无冲突时 conflict_detected=False", not plan.conflict_detected)
	check("只有目标任务一条变更", len(plan.changes) == 1, str(len(plan.changes)))
	check("A02 保持原日期", plan.changes[0].task_id == "A01")


def test_dedup_minutes(tmp: Path) -> None:
	print("\n[8] 老师 2.2 验收标准：同一条通知输入两次，只保留一条对应记录")
	store = make_store(tmp)
	text = (Path(__file__).resolve().parent.parent / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
	extracted = [{"name": "项目需求初稿", "owner": "小林", "due": "2026-12-23", "depends_on_names": []}]
	_, added1, is_new1 = store.add_from_minutes(text, extracted)
	_, added2, is_new2 = store.add_from_minutes(text, extracted)  # 同一份纪要再来一次
	check("第一次入库成功", is_new1 and added1 == ["A01"])
	check("第二次防重跳过", (not is_new2) and added2 == [], f"{is_new2=} {added2=}")
	check("任务表仍只有一条记录", len(store.load().tasks) == 1)


def test_confirm_happy_path(tmp: Path) -> None:
	print("\n[9] 老师 4.4 确认分支：确认后保存并回读核对")
	store = make_store(tmp)
	seed_meeting(store)
	agent = OfficeAgent(None, None, None, store, memory=None, confirmer=lambda detail: True)
	result = agent._tool_confirm_reschedule("A01", "2026-12-25")
	check("返回保存并回读说明", "已保存并回读核对" in result, result)
	check("回读 A01=2026-12-25", store.load().find("A01").due == date(2026, 12, 25))
	check("回读 A02=2026-12-28", store.load().find("A02").due == date(2026, 12, 28))
	check("A03 不受影响", store.load().find("A03").due == date(2026, 12, 25))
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
