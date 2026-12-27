#!/usr/bin/env python3
"""会议任务跟踪智能体 — CLI 入口。

用法（在项目根目录执行）：
    python src/main.py meeting data/sample_meeting.txt --today 2026-12-22   # 导入一篇推进会纪要（分拣改期与新任务）
    python src/main.py ask "把 A01 版本需求冻结从本周三改到本周五" --today 2026-12-22   # 处理一条改期指令
    python src/main.py status                                             # 查看任务表
    python src/main.py demo --today 2026-12-22                             # 一键演示（基线 → 取消 → 确认 → 防重）

说明：
    --today   锚定"今天"的日期（YYYY-MM-DD），让"本周五"这类相对说法可复现；
    --yes     处理纪要/改期时自动确认（免交互，测试/演示用），默认弹 y/N 确认。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from agents.office.office_agent import OfficeAgent
from agents.office.task_extractor import TaskExtractor
from config import Config
from inherit.llm.client import LLMClient
from inherit.llm.tool_client import ToolLLMClient
from inherit.memory.conversation_memory import ConversationMemory
from inherit.prompt.prompt_manager import PromptManager
from inherit.utils.path import get_prj_root
from models.task import TaskRecord, TaskTable
from tools.task_store import TaskStore


def baseline_table() -> TaskTable:
	"""软件版本上线流水线的基线任务表（A01→A02→A03 依赖链 + 独立任务 A04）。"""
	return TaskTable(
		tasks=[
			TaskRecord(task_id="A01", name="版本需求冻结", owner="方远", due=date(2026, 12, 23)),
			TaskRecord(task_id="A02", name="功能开发联调", owner="郑凯", due=date(2026, 12, 24), depends_on=["A01"]),
			TaskRecord(task_id="A03", name="回归测试验收", owner="何静", due=date(2026, 12, 25), depends_on=["A02"]),
			TaskRecord(task_id="A04", name="回滚预案准备", owner="高翔", due=date(2026, 12, 25)),
		],
		minutes_digests=[],
	)


def ensure_baseline(store: TaskStore) -> None:
	"""首次运行（任务表文件尚不存在）时写入基线任务，便于直接导入纪要演示。"""
	if not store._path.exists():
		store.save(baseline_table())


def _build_clients(cfg: Config):
	"""创建 LLM 客户端与提示词管理器（沿用课程框架的构造方式）。"""
	# api_key_env 先按环境变量名取，取不到就把配置值当密钥明文用（课程模板的兼容写法）
	api_key = os.getenv(cfg.llm.api_key_env, cfg.llm.api_key_env)
	llm = LLMClient(
		api_key=api_key,
		base_url=cfg.llm.base_url,
		model=cfg.llm.model,
		temperature=cfg.generation.temperature,
		top_p=cfg.generation.top_p,
		max_tokens=cfg.generation.max_tokens,
	)
	tool_llm = ToolLLMClient(
		api_key=api_key,
		base_url=cfg.llm.base_url,
		model=cfg.llm.model,
		temperature=cfg.generation.temperature,
		top_p=cfg.generation.top_p,
		max_tokens=cfg.generation.max_tokens,
	)
	pm = PromptManager(get_prj_root() / "prompts")
	return llm, tool_llm, pm


def _build_agent(
		cfg: Config, auto_yes: bool, today: date, confirmer=None, on_event=None, store: TaskStore | None = None
) -> OfficeAgent:
	llm, tool_llm, pm = _build_clients(cfg)
	if store is None:
		store = TaskStore(get_prj_root() / "data" / "task_table.json")
	memory = ConversationMemory(
		storage_dir=get_prj_root() / "data" / "sessions",
		session_id="office",
		llm_client=llm,
		prompt_manager=pm,
	)
	if confirmer is None and auto_yes:
		confirmer = lambda detail: True  # --yes 免交互；默认弹 y/N 确认
	return OfficeAgent(llm, tool_llm, pm, store, memory, confirmer=confirmer, today=today, on_event=on_event)


def _print_table(store: TaskStore) -> None:
	table = store.load()
	if not table.tasks:
		print("（任务表为空）")
		return
	for t in table.tasks:
		deps = f"，依赖 {','.join(t.depends_on)}" if t.depends_on else ""
		print(f"  {t.task_id}  {t.name}  |  {t.owner}  |  截止 {t.due}{deps}")


def process_minutes(
		minutes_text: str,
		today: date,
		confirmer: Callable[[str], bool],
		on_log: Callable[[str], None] = print,
		on_event: Callable[[str], None] | None = None,
		store: TaskStore | None = None,
) -> dict:
	"""导入一篇推进会纪要（编排层，日期计算与写入仍由原业务模块完成）。

	处理顺序：
	  1. 防重：纪要指纹已记录过则整篇跳过（不改任何数据）；
	  2. 分拣：LLM 结合当前任务表把决议分成「已有任务改期」和「新任务」，忽略讨论意见；
	  3. 改期：逐项交给 OfficeAgent 走工具调用循环与程序级确认门；任一改期未获确认/未生效，
	     整批中止——新任务不入库、指纹不记录，任务表保持导入前原值；
	  4. 入库：全部改期生效后，把新任务写入任务表并记录纪要指纹（防重）。
	"""
	prj = get_prj_root()
	if store is None:
		store = TaskStore(prj / "data" / "task_table.json")
	cfg = Config.from_yaml(None)

	digest = TaskStore.digest(minutes_text)
	before_table = store.load()
	if digest in before_table.minutes_digests:
		on_log(f"防重命中：该纪要指纹（SHA-256 前 16 位 {digest}）已处理过，整篇跳过；任务表仍为 {len(before_table.tasks)} 条")
		return {"status": "duplicate", "added": [], "tasks": before_table}

	llm, _, pm = _build_clients(cfg)
	extractor = TaskExtractor(llm, pm)
	on_log(f"正在分拣整篇纪要（锚点日期 {today.isoformat()}，当前任务表 {len(before_table.tasks)} 条）…")
	items = extractor.classify(minutes_text, before_table.tasks, today)
	reschedules = [it for it in items if it.kind == "reschedule"]
	news = [it for it in items if it.kind == "new"]
	on_log(f"分拣结果：已有任务改期 {len(reschedules)} 项，新任务 {len(news)} 项（讨论意见与「不变」事项不进入任务表）")
	for it in reschedules:
		on_log(f"  [改期] {it.target_id or '-'} {it.name} → {it.due}")
	for it in news:
		dep = f"（依赖：{'、'.join(it.depends_on_names)}）" if it.depends_on_names else ""
		on_log(f"  [新任务] {it.name}｜负责人 {it.owner}｜截止 {it.due}{dep}")

	# 先处理改期：任何一项被取消或未能写入，立即中止整批，保证取消时任务表零改动
	for idx, it in enumerate(reschedules, 1):
		on_log(f"— 处理第 {idx}/{len(reschedules)} 项改期 —")
		rejected = {"flag": False}

		def guarded(detail: str) -> bool:
			ok = confirmer(detail)
			if not ok:
				rejected["flag"] = True
			return ok

		agent = _build_agent(cfg, False, today, confirmer=guarded, on_event=on_event, store=store)
		ref = it.target_id or it.name
		instruction = f"会议纪要改期决议：把任务 {ref}（名称：{it.name}）的截止日期改为 {it.due}。请按流程处理。"
		reply = agent.ask(instruction)
		on_log(f"智能体回复：{reply}")

		current = store.load()
		rec = current.find(it.target_id) if it.target_id else None
		if rec is None:
			matches = current.find_by_name(it.name)
			rec = matches[0] if len(matches) == 1 else None
		if rejected["flag"] or rec is None or rec.due.isoformat() != it.due:
			on_log("本项改期未生效（用户取消或需补充信息），按批次原子规则中止本次导入：新任务不入库、指纹不记录，任务表保持原值。")
			return {"status": "cancelled", "added": [], "tasks": current}

	new_payloads = [
		{"name": it.name, "owner": it.owner, "due": it.due, "depends_on_names": it.depends_on_names}
		for it in news
	]
	table, added, is_new = store.add_from_minutes(minutes_text, new_payloads)
	if is_new:
		on_log(f"新任务入库完成：新增 {len(added)} 条（编号 {'、'.join(added) or '无'}），已记录纪要指纹 {digest}，本次纪要全部处理完毕。")
	else:
		on_log(f"新任务入库跳过（指纹 {digest} 已存在）。")
	return {"status": "processed", "added": added, "tasks": table}


def cmd_meeting(cfg: Config, minutes_path: Path, today: date, auto_yes: bool) -> None:
	text = minutes_path.read_text(encoding="utf-8")
	store = TaskStore(get_prj_root() / "data" / "task_table.json")
	print(f"📄 导入会议纪要: {minutes_path.name}")
	process_minutes(
		text, today,
		confirmer=(lambda detail: (print(detail), True)[1]) if auto_yes else _interactive_confirm,
		store=store,
	)
	print("📋 当前任务表：")
	_print_table(store)


def _interactive_confirm(detail: str) -> bool:
	print(detail)
	return input("  确认执行以上改期？(y/N): ").strip().lower() == "y"


def cmd_ask(cfg: Config, request: str, auto_yes: bool, today: date) -> None:
	agent = _build_agent(cfg, auto_yes, today)
	print(f"📩 收到请求: {request}")
	reply = agent.ask(request)
	print(f"\n💬 智能体回复:\n{reply}")


def cmd_demo(cfg: Config, today: date) -> None:
	"""一键演示：恢复基线 → 导入纪要取消分支 → 再次导入确认分支 → 重复导入防重。"""
	prj = get_prj_root()
	store = TaskStore(prj / "data" / "task_table.json")
	store.save(baseline_table())
	session = prj / "data" / "sessions" / "office.json"
	if session.exists():
		session.unlink()
	text = (prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
	print("已恢复基线任务表（A01~A04）并重置会话记忆")
	_print_table(store)

	print("\n" + "=" * 60)
	print("步骤 1：导入推进会纪要 —— 改期选择『取消』，整批不落盘")
	print("=" * 60)
	process_minutes(text, today, confirmer=lambda d: (print(d), False)[1], store=store)

	print("\n" + "=" * 60)
	print("步骤 2：再次导入同一篇纪要 —— 改期选择『确认』，顺延与新增一并生效")
	print("=" * 60)
	process_minutes(text, today, confirmer=lambda d: (print(d), True)[1], store=store)

	print("\n" + "=" * 60)
	print("步骤 3：第三次导入同一篇纪要 —— 指纹防重跳过")
	print("=" * 60)
	process_minutes(text, today, confirmer=lambda d: (print(d), True)[1], store=store)
	print("📋 最终任务表：")
	_print_table(store)


def main() -> None:
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(errors="replace")
	common = argparse.ArgumentParser(add_help=False)
	common.add_argument("--config", "-c", default=None, help="配置文件路径")
	common.add_argument("--today", default=None, help="锚点日期 YYYY-MM-DD（默认系统当天）")
	parser = argparse.ArgumentParser(description="会议任务跟踪智能体")
	sub = parser.add_subparsers(dest="command", required=True)

	p_meeting = sub.add_parser("meeting", parents=[common], help="导入一篇项目推进会纪要（分拣改期与新任务）")
	p_meeting.add_argument("minutes", type=Path, help="纪要文本文件路径")
	p_meeting.add_argument("--yes", action="store_true", help="自动确认改期（免交互）")

	p_ask = sub.add_parser("ask", parents=[common], help="处理一条改期指令（如单条改期）")
	p_ask.add_argument("request", help="自然语言改期指令")
	p_ask.add_argument("--yes", action="store_true", help="自动确认改期（测试/演示用）")

	sub.add_parser("status", parents=[common], help="查看任务表")
	sub.add_parser("demo", parents=[common], help="一键演示：基线 → 取消分支 → 确认分支 → 防重")

	args = parser.parse_args()
	cfg = Config.from_yaml(args.config)
	today = date.fromisoformat(args.today) if args.today else date.today()
	store = TaskStore(get_prj_root() / "data" / "task_table.json")
	ensure_baseline(store)

	if args.command == "meeting":
		cmd_meeting(cfg, args.minutes, today, args.yes)
	elif args.command == "ask":
		cmd_ask(cfg, args.request, args.yes, today)
	elif args.command == "status":
		_print_table(store)
	elif args.command == "demo":
		cmd_demo(cfg, today)


if __name__ == "__main__":
	main()
