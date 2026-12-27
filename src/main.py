#!/usr/bin/env python3
"""会议任务跟踪智能体 — CLI 入口。

用法（在项目根目录执行）：
    python src/main.py init data/sample_meeting.txt   # 提取纪要任务入库（同一份纪要重复执行不会重复入库）
    python src/main.py ask "把 A01 初稿从本周三改到本周五" --today 2026-12-22
    python src/main.py status                         # 查看任务表
    python src/main.py demo --today 2026-12-22        # 老师课堂案例全流程演示（取消 + 确认两个分支）

说明：
    --today   锚定"今天"的日期（YYYY-MM-DD），让"本周五"这类相对说法可复现；
    --yes     ask 时自动确认改期（免交互，测试/演示用），默认弹 y/N 确认。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from agents.office.office_agent import OfficeAgent
from agents.office.task_extractor import TaskExtractor
from config import Config
from inherit.llm.client import LLMClient
from inherit.llm.tool_client import ToolLLMClient
from inherit.memory.conversation_memory import ConversationMemory
from inherit.prompt.prompt_manager import PromptManager
from inherit.utils.path import get_prj_root
from tools.task_store import TaskStore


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


def _build_agent(cfg: Config, auto_yes: bool, today: date, confirmer=None, on_event=None) -> OfficeAgent:
	llm, tool_llm, pm = _build_clients(cfg)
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


def cmd_init(cfg: Config, minutes_path: Path) -> None:
	"""感知环节：读纪要 → LLM 提取任务 → 入库（带防重）。"""
	text = minutes_path.read_text(encoding="utf-8")
	store = TaskStore(get_prj_root() / "data" / "task_table.json")
	llm, _, pm = _build_clients(cfg)
	extractor = TaskExtractor(llm, pm)

	print(f"📄 读取纪要: {minutes_path.name}")
	result = extractor.extract(text)
	print(f"🧠 提取到 {len(result.tasks)} 条任务：")
	for t in result.tasks:
		dep = f"（依赖: {'、'.join(t.depends_on_names)}）" if t.depends_on_names else ""
		print(f"   - {t.name} | {t.owner} | 截止 {t.due}{dep}")

	table, added, is_new = store.add_from_minutes(text, [t.model_dump() for t in result.tasks])
	if is_new:
		print(f"✅ 已入库，分配编号: {'、'.join(added)}")
	else:
		print("ℹ️ 这份纪要此前已入库过，按防重规则跳过（任务表只保留一条对应记录）")
	_print_table(store)


def cmd_ask(cfg: Config, request: str, auto_yes: bool, today: date) -> None:
	"""思考 + 行动 + 记忆环节：处理一条改期请求。"""
	agent = _build_agent(cfg, auto_yes, today)
	print(f"📩 收到请求: {request}")
	reply = agent.ask(request)
	print(f"\n💬 智能体回复:\n{reply}")


def cmd_demo(cfg: Config, today: date) -> None:
	"""老师课堂案例（4.4）完整演示：入库 → 改期请求 → 取消分支 → 确认分支。"""
	prj = get_prj_root()
	store = TaskStore(prj / "data" / "task_table.json")

	print("=" * 60)
	print("步骤 1：把示例纪要入库（感知）")
	print("=" * 60)
	cmd_init(cfg, prj / "data" / "sample_meeting.txt")

	print()
	print("=" * 60)
	print("步骤 2：改期请求 —— 选择『取消』，两项日期应保持原值")
	print("=" * 60)
	agent_no = _build_agent(cfg, auto_yes=False, today=today,
	                        confirmer=lambda detail: (print(detail), False)[1])  # 演示：固定选取消
	reply = agent_no.ask("小林提出：把 A01 初稿从本周三改到本周五（2026-12-25）。请处理。")
	print(f"\n💬 {reply}")
	print("📋 取消后的任务表：")
	_print_table(store)

	print()
	print("=" * 60)
	print("步骤 3：同样的改期请求 —— 选择『确认』，保存并回读核对")
	print("=" * 60)
	agent_yes = _build_agent(cfg, auto_yes=False, today=today,
	                        confirmer=lambda detail: (print(detail), True)[1])  # 演示：固定选确认
	reply = agent_yes.ask("小林提出：把 A01 初稿从本周三改到本周五（2026-12-25）。请处理。")
	print(f"\n💬 {reply}")
	print("📋 确认后的任务表：")
	_print_table(store)


def main() -> None:
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(errors="replace")
	common = argparse.ArgumentParser(add_help=False)
	common.add_argument("--config", "-c", default=None, help="配置文件路径")
	common.add_argument("--today", default=None, help="锚点日期 YYYY-MM-DD（默认系统当天）")
	parser = argparse.ArgumentParser(description="会议任务跟踪智能体")
	sub = parser.add_subparsers(dest="command", required=True)

	p_init = sub.add_parser("init", parents=[common], help="提取会议纪要任务入库")
	p_init.add_argument("minutes", type=Path, help="纪要文本文件路径")

	p_ask = sub.add_parser("ask", parents=[common], help="处理一条请求（如改期）")
	p_ask.add_argument("request", help="自然语言请求")
	p_ask.add_argument("--yes", action="store_true", help="自动确认改期（测试/演示用）")

	sub.add_parser("status", parents=[common], help="查看任务表")
	sub.add_parser("demo", parents=[common], help="老师课堂案例全流程演示")

	args = parser.parse_args()
	try:
		cfg = Config.from_yaml(args.config)
	except FileNotFoundError as e:
		print(f"❌ {e}")
		sys.exit(1)

	today = date.fromisoformat(args.today) if args.today else date.today()
	store = TaskStore(get_prj_root() / "data" / "task_table.json")

	if args.command == "init":
		cmd_init(cfg, args.minutes)
	elif args.command == "ask":
		cmd_ask(cfg, args.request, args.yes, today)
	elif args.command == "status":
		_print_table(store)
	elif args.command == "demo":
		cmd_demo(cfg, today)


if __name__ == "__main__":
	main()
