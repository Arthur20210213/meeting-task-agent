#!/usr/bin/env python3
"""会议任务跟踪智能体 — 实验演示客户端（Tkinter，仅用 Python 标准库，不装新依赖）。

用法（在项目根目录执行）：
    python src/gui.py                                     # 打开演示窗口，手动点按钮
    python src/gui.py --autorun demo                      # 启动后自动跑一遍全流程演示（截图/录屏用）
    python src/gui.py --autorun demo --export out.txt     # 演示结束后把过程记录导出到文件

定位：
    窗口只是"展示壳"，业务逻辑全部复用 office_agent / task_planner / task_store，与 CLI（src/main.py）等价；
    改期确认门用弹窗实现，模型同样无法绕过。每个步骤在过程记录里标注对应的
    智能体环节（感知 / 思考 / 行动 / 记忆）与验收标准，便于对照实验报告 3.2 / 3.3 评分。
"""

from __future__ import annotations

import argparse
import json
import queue
import shutil
import sys
import tempfile
import threading
import traceback
from datetime import date
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from agents.office.office_agent import OfficeAgent
from config import Config
from inherit.utils.path import get_prj_root
from main import _build_agent, _build_clients, baseline_table, ensure_baseline, process_minutes
from models.task import TaskTable
from tools.task_store import TaskStore

DEFAULT_TODAY = "2026-12-22"

# 帮助弹窗内容：评审快速导读（与实验报告 3.2 / 3.3 / 3.5 对应）
HELP_SECTIONS: list[tuple[str, list[str]]] = [
	("一、实验内容", [
		"实验目标：面向软件版本上线场景（需求冻结 → 开发联调 → 回归测试 → 灰度观察），导入项目推进会纪要后自动分拣改期决定与新任务，走通「感知 → 思考 → 行动 → 记忆」；核心技术为工具调用、记忆机制、任务规划与分解。",
		"基线任务表（首次运行自动写入 data/task_table.json）：",
		"    A01 版本需求冻结｜方远｜2026-12-23（周三）",
		"    A02 功能开发联调｜郑凯｜2026-12-24（依赖 A01）",
		"    A03 回归测试验收｜何静｜2026-12-25（依赖 A02）",
		"    A04 回滚预案准备｜高翔｜2026-12-25（无依赖）",
		"推进会纪要 data/sample_meeting.txt（2026-12-22 周二）：决议① A01 从「本周三」延到「本周五」；决议② 新增「灰度发布观察」（高翔，2026-12-30，依赖回归测试验收）；决议③ A04 不变；另含 2 条讨论意见（不执行）。",
		"锚点日期 2026-12-22（周二）：换算「本周三 / 本周五」的基准，可在窗口顶部修改。",
		"实现要点：整篇纪要 LLM 分拣（改期 / 新任务 / 忽略讨论）→ 改期走 ReAct 工具循环与程序级确认门（模型不能绕过）→ 批次原子（改期被取消则整批不落盘）→ 新任务入库 + 纪要指纹防重 → 下游依赖逐层顺延（纯程序）→ 原子写入与回读核对。",
	]),
	("二、实验预期结果（点「▶ 一键全流程演示」自动执行并核对）", [
		"步骤 1 取消分支：导入推进会纪要，确认门选「取消」→ A01~A04 原值不变，新任务与纪要指纹均不写入。",
		"步骤 2 确认分支：再次导入同一篇纪要，选「确认写入」→ A01 12-23 → 12-25；A02 冲突顺延 12-24 → 12-28（下周一）；A03 被 A02 继续挤后 12-25 → 12-29（周二）；A04 不变。新任务入库为 A05 灰度发布观察（12-30，依赖 A03；12-30 晚于 A03 新日期，不冲突不再顺延）。",
		"步骤 3 防重：第三次导入同一篇纪要 → 纪要指纹命中整篇跳过，任务表仍为 5 条，不产生重复任务。",
		"异常分支 ③ 同名任务：两条「联调环境修复」只按名称改期 → 追问任务编号，记录不被覆盖。",
		"异常分支 ④ 写入失败：任务表设为只读 → 如实报告写入失败，原文件字节不变、无部分更新。",
		"最终任务表：A01 12-25 ／ A02 12-28 ／ A03 12-29 ／ A04 12-25 ／ A05 12-30（与实验报告 3.2 / 3.3 一致）。",
	]),
	("三、客户端使用说明", [
		"顶部「锚点日期 (--today)」：默认 2026-12-22，修改后按新基准换算相对日期。",
		"右下角「会议纪要」输入区：可直接粘贴/编辑整篇纪要，或点「选择纪要文件…」导入 .txt；点「处理这篇纪要」走真实分拣、确认门弹窗与入库流程。",
		"▶ 一键全流程演示：恢复基线任务表并重置会话记忆后，自动跑 取消分支 → 确认分支 → 重复导入防重，结束自动核对（覆盖任务表前会弹窗确认）。",
		"① 单独导入样例纪要（确认门由你亲手点）；② 同一纪要再次导入验证防重；③④ 使用临时任务表演示异常分支，不改动主任务表。",
		"「清空记录 / 导出记录… / 重置任务表」：导出过程记录为文本；重置会清空 data/task_table.json（不可撤销，弹窗确认）。",
		"命令行等价命令：python src/main.py meeting data/sample_meeting.txt --today 2026-12-22（或 python src/main.py demo --today 2026-12-22）。",
	]),
	("四、对照评分材料", [
		"实验报告：3.2 核心功能展示（运行截图、改期前后核对表）、3.3 结果核对、3.5 测试结果（tests/run_tests.py 36 项断言）。",
		"运行记录 docs/run-records/01~05（05 为本客户端一键演示导出）；截图 docs/screenshots/gui.png、gui-gate.png、help.png。",
	]),
]

# 界面配色
BG = "#eef1f5"
DARK = "#1f4e79"
ACCENT = "#2f6fa5"
PANEL = "#f7f9fb"
BORDER = "#c9d3de"

UI_FONT = ("Microsoft YaHei UI", 9)
UI_FONT_B = ("Microsoft YaHei UI", 9, "bold")
LOG_FONT = ("Microsoft YaHei UI", 10)


def _window_title() -> str:
	return "MeetingTask 会议任务跟踪智能体 · 实验演示客户端"


class DemoApp:
	"""实验演示窗口：左侧实验步骤按钮，右侧过程记录 + 当前任务表 + 自由请求输入。"""

	def __init__(self, root: tk.Tk, autorun: bool = False, export_path: str | None = None) -> None:
		self.root = root
		self.prj = get_prj_root()
		self.q: queue.Queue = queue.Queue()
		self.busy = False
		self._in_pump = False
		self._last_changed: list[str] = []
		self.action_buttons: list[tk.Button] = []
		self._auto_export = Path(export_path) if export_path else None

		root.title(_window_title())
		root.configure(bg=BG)
		w = min(1300, root.winfo_screenwidth() - 60)
		h = min(880, root.winfo_screenheight() - 80)
		root.geometry(f"{w}x{h}+{max(0, (root.winfo_screenwidth() - w) // 2)}+{max(0, (root.winfo_screenheight() - h) // 2 - 20)}")
		root.minsize(1060, 640)
		root.protocol("WM_DELETE_WINDOW", self._on_close)

		ensure_baseline(TaskStore(self.prj / "data" / "task_table.json"))
		self._build_ui()
		self._refresh_table(self._load_table_rows(), [])
		self._intro()
		self.root.after(50, self._pump)
		if autorun:
			self.root.after(700, lambda: self._on_demo(auto=True))

	# ---- 界面 ----

	def _build_ui(self) -> None:
		# 顶部标题栏
		header = tk.Frame(self.root, bg=DARK, height=64)
		header.pack(fill="x")
		header.pack_propagate(False)
		# 右侧控件先 pack，窗口变窄时优先保住（副标题最后占据剩余宽度）
		tk.Label(header, text="锚点日期 (--today)", bg=DARK, fg="#cfe0ef", font=UI_FONT).pack(side="right", padx=(0, 6))
		self.today_var = tk.StringVar(value=DEFAULT_TODAY)
		tk.Entry(header, textvariable=self.today_var, width=11, font=("Consolas", 10), justify="center",
		         relief="flat").pack(side="right", padx=(0, 12), ipady=3)
		help_btn = tk.Button(header, text="？ 实验说明", command=self._show_help, bg="white", fg=DARK,
		                     activebackground="#d9e8f5", activeforeground=DARK, font=UI_FONT_B,
		                     relief="flat", padx=10, pady=3, cursor="hand2")
		help_btn.pack(side="right", padx=(0, 14))
		tk.Label(header, text="会议任务跟踪智能体 · 实验演示", bg=DARK, fg="white",
		         font=("Microsoft YaHei UI", 15, "bold")).pack(side="left", padx=(16, 10))
		tk.Label(header, text="感知 → 思考 → 行动 → 记忆｜工具调用 · 记忆机制 · 任务规划与分解",
		         bg=DARK, fg="#cfe0ef", font=UI_FONT).pack(side="left", pady=(6, 0))

		# 底部状态栏
		status_bar = tk.Frame(self.root, bg="#dde3ea", height=26)
		status_bar.pack(side="bottom", fill="x")
		self.status_var = tk.StringVar(value="就绪")
		tk.Label(status_bar, textvariable=self.status_var, bg="#dde3ea", fg="#3c4b5a",
		         font=UI_FONT, anchor="w").pack(side="left", padx=10)
		tk.Label(status_bar, text="业务逻辑与 CLI（src/main.py）一致，窗口只做展示", bg="#dde3ea", fg="#6b7885",
		         font=UI_FONT, anchor="e").pack(side="right", padx=10)

		body = tk.Frame(self.root, bg=BG)
		body.pack(fill="both", expand=True, padx=10, pady=(8, 6))

		# 左侧：操作面板
		left = tk.Frame(body, bg=PANEL, width=304, highlightbackground=BORDER, highlightthickness=1)
		left.pack(side="left", fill="y")
		left.pack_propagate(False)
		inner = tk.Frame(left, bg=PANEL)
		inner.pack(fill="both", expand=True, padx=12, pady=12)

		def section(text: str) -> None:
			tk.Label(inner, text=text, bg=PANEL, fg="#7a8796", font=UI_FONT_B).pack(anchor="w", pady=(8, 3))

		section("一键演示")
		demo_btn = tk.Button(inner, text="▶  一键全流程演示", command=self._on_demo, bg=DARK, fg="white",
		                     activebackground=ACCENT, activeforeground="white", font=("Microsoft YaHei UI", 10, "bold"),
		                     relief="flat", pady=8, cursor="hand2")
		demo_btn.pack(fill="x")
		self.action_buttons.append(demo_btn)
		tk.Label(inner, text="恢复基线任务表后自动跑：纪要改期取消 →\n再次导入确认并新增任务 → 防重核对",
		         bg=PANEL, fg="#7a8796", font=UI_FONT, justify="left", wraplength=270).pack(anchor="w", pady=(4, 0))

		section("分步演示")
		steps = [
			("① 导入样例推进会纪要\n（改期确认门 + 新任务入库）", self._on_import_sample),
			("② 同一纪要再次导入\n（指纹防重跳过）", self._on_dedup),
			("③ 异常｜同名任务追问编号\n（临时任务表）", self._on_same_name),
			("④ 异常｜写入失败不留部分更新\n（临时任务表）", self._on_write_fail),
		]
		for text, cmd in steps:
			btn = tk.Button(inner, text=text, command=cmd, bg="white", fg="#1f3550", activebackground="#e3eef8",
			                font=UI_FONT, relief="solid", bd=1, anchor="w", justify="left", wraplength=264,
			                padx=8, pady=4, cursor="hand2")
			btn.pack(fill="x", pady=2)
			self.action_buttons.append(btn)

		section("记录与重置")
		row = tk.Frame(inner, bg=PANEL)
		row.pack(fill="x")
		for text, cmd in [("清空记录", self._on_clear_log), ("导出记录…", self._on_export_log)]:
			btn = tk.Button(row, text=text, command=cmd, bg="#e9edf2", fg="#33475c", activebackground="#d8dee6",
			                font=UI_FONT, relief="flat", pady=5, cursor="hand2")
			btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
			self.action_buttons.append(btn)
		reset_btn = tk.Button(inner, text="重置任务表（清空 data/task_table.json）", command=self._on_reset_table,
		                      bg="#e9edf2", fg="#a44200", activebackground="#f3dfcc", font=UI_FONT, relief="flat",
		                      wraplength=264, justify="center", pady=5, cursor="hand2")
		reset_btn.pack(fill="x", pady=(6, 0))
		self.action_buttons.append(reset_btn)

		tk.Label(inner, text="导入纪要逐项弹确认门：任一改期取消则\n整批不落盘；确认后原子保存并回读核对。",
		         bg=PANEL, fg="#7a8796", font=UI_FONT, justify="left", wraplength=264).pack(anchor="w", pady=(10, 0), side="bottom")

		# 右侧：过程记录 + 任务表 + 输入栏
		right = tk.Frame(body, bg=BG)
		right.pack(side="left", fill="both", expand=True, padx=(10, 0))

		tk.Label(right, text="实验过程记录（步骤 · 能力标签 · 工具调用 · 确认门 · 回读核对）",
		         bg=BG, fg="#1f3550", font=UI_FONT_B).pack(anchor="w")
		log_frame = tk.Frame(right, bg=BORDER, bd=1, relief="solid")
		log_frame.pack(fill="both", expand=True, pady=(3, 8))
		self.log = tk.Text(log_frame, wrap="word", bg="white", fg="#1f2933", font=LOG_FONT, height=14,
		                   relief="flat", padx=12, pady=8, spacing1=1, spacing3=1, state="disabled")
		log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
		self.log.configure(yscrollcommand=log_scroll.set)
		log_scroll.pack(side="right", fill="y")
		self.log.pack(side="left", fill="both", expand=True)
		self._init_log_tags()

		# 任务表
		self.table_title_var = tk.StringVar(value="当前任务表 data/task_table.json")
		tk.Label(right, textvariable=self.table_title_var, bg=BG, fg="#1f3550", font=UI_FONT_B).pack(anchor="w")
		tree_frame = tk.Frame(right, bg=BORDER, bd=1, relief="solid")
		tree_frame.pack(fill="x", pady=(3, 8))
		style = ttk.Style()
		style.configure("Task.Treeview", font=UI_FONT, rowheight=24)
		style.configure("Task.Treeview.Heading", font=UI_FONT_B)
		self.tree = ttk.Treeview(tree_frame, columns=("id", "name", "owner", "due", "deps"), show="headings",
		                         height=5, style="Task.Treeview")
		for col, text, width, anchor in [
			("id", "编号", 70, "center", ),
			("name", "任务名称", 260, "w"),
			("owner", "负责人", 90, "center"),
			("due", "截止日期", 140, "center"),
			("deps", "依赖", 140, "center"),
		]:
			self.tree.heading(col, text=text)
			self.tree.column(col, width=width, anchor=anchor, stretch=(col == "name"))
		self.tree.tag_configure("changed", background="#ffe2b8", foreground="#7a3e00")
		self.tree.pack(fill="x")
		self.table_info_var = tk.StringVar(value="任务表：0 条任务")
		tk.Label(right, textvariable=self.table_info_var, bg=BG, fg="#6b7885", font=UI_FONT).pack(anchor="w", pady=(0, 6))

		# 会议纪要输入（粘贴整篇或选择文件导入）
		input_bar = tk.Frame(right, bg=BG)
		input_bar.pack(fill="x")
		tk.Label(input_bar, text="会议纪要输入（整篇导入：自动分拣改期与新任务）", bg=BG, fg="#1f3550",
		         font=UI_FONT_B).pack(side="left")
		file_btn = tk.Button(input_bar, text="选择纪要文件…", command=self._on_pick_file, bg="white",
		                     fg="#1f3550", activebackground="#e3eef8", font=UI_FONT, relief="solid", bd=1,
		                     padx=8, pady=2, cursor="hand2")
		file_btn.pack(side="left", padx=(12, 6))
		self.action_buttons.append(file_btn)
		send_btn = tk.Button(input_bar, text="处理这篇纪要", command=self._on_process_text, bg=DARK, fg="white",
		                     activebackground=ACCENT, activeforeground="white", font=UI_FONT_B, relief="flat",
		                     padx=14, pady=2, cursor="hand2")
		send_btn.pack(side="right")
		self.action_buttons.append(send_btn)
		minutes_frame = tk.Frame(right, bg=BORDER, bd=1, relief="solid")
		minutes_frame.pack(fill="x", pady=(3, 0))
		default_minutes = (self.prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
		self.minutes_text = tk.Text(minutes_frame, wrap="word", font=UI_FONT, height=4, bg="white",
		                            fg="#1f2933", relief="flat", padx=8, pady=4)
		self.minutes_text.insert("1.0", default_minutes)
		self.minutes_text.pack(fill="x")

	def _init_log_tags(self) -> None:
		self.log.tag_configure("normal", foreground="#1f2933")
		self.log.tag_configure("banner", foreground=DARK, font=("Microsoft YaHei UI", 11, "bold"))
		self.log.tag_configure("ability", foreground="#0f6b5c", font=UI_FONT_B, lmargin1=12, lmargin2=12)
		self.log.tag_configure("sub", foreground="#1f3550", font=UI_FONT_B)
		self.log.tag_configure("input", foreground="#44515f", background="#f4f6f8", lmargin1=14, lmargin2=14)
		self.log.tag_configure("round", foreground="#1f4e79", font=UI_FONT_B)
		self.log.tag_configure("tool", foreground="#0b5394")
		self.log.tag_configure("result", foreground="#4a5a6a")
		self.log.tag_configure("gate", foreground="#a35a00", font=UI_FONT_B)
		self.log.tag_configure("reply", foreground="#10243a", background="#eaf3fb", font=UI_FONT_B,
		                       lmargin1=14, lmargin2=14)
		self.log.tag_configure("ok", foreground="#1a7a34")
		self.log.tag_configure("warn", foreground="#a35a00")
		self.log.tag_configure("err", foreground="#b3261e", font=UI_FONT_B)
		self.log.tag_configure("dim", foreground="#7a8796")
		self.log.tag_configure("rule", foreground="#c3ccd6")

	# ---- 日志与表格刷新（主线程）----

	def _log_line(self, text: str, tag: str = "normal") -> None:
		self.log.configure(state="normal")
		self.log.insert("end", text.rstrip("\n") + "\n", tag)
		self.log.configure(state="disabled")
		self.log.see("end")

	def _intro(self) -> None:
		self._log_line("欢迎使用会议任务跟踪智能体实验演示客户端。点右上角「？ 实验说明」可查看评审导读（实验内容 · 使用说明 · 预期结果）。", "sub")
		self._log_line("使用方式：点「一键全流程演示」自动跑完并核对；或在右下角粘贴/导入一篇推进会纪要后点「处理这篇纪要」。", "normal")
		self._log_line(f"锚点日期默认 {DEFAULT_TODAY}，与示例纪要里的“本周三 / 本周五”换算一致；每个步骤都会标注对应的智能体环节（感知 / 思考 / 行动 / 记忆）与验收标准。", "normal")
		self._log_line("", "normal")

	def _load_table_rows(self) -> list[dict]:
		table = TaskStore(self.prj / "data" / "task_table.json").load()
		return [{"task_id": t.task_id, "name": t.name, "owner": t.owner,
		         "due": t.due.isoformat(), "depends_on": t.depends_on} for t in table.tasks]

	def _refresh_table(self, rows: list[dict], changed: list[str]) -> None:
		self.tree.delete(*self.tree.get_children())
		changed = changed or []
		for r in rows:
			deps = "、".join(r["depends_on"]) if r["depends_on"] else "—"
			tags = ("changed",) if r["task_id"] in changed else ()
			self.tree.insert("", "end", values=(r["task_id"], r["name"], r["owner"], r["due"], deps), tags=tags)
		info = f"任务表：{len(rows)} 条任务"
		if changed:
			info += f"    本次变更：{'、'.join(changed)}（已高亮）"
		self.table_info_var.set(info)

	# ---- 线程间通信：worker 只往队列放事件，界面更新都在主线程 ----

	def _emit_log(self, text: str, tag: str = "normal") -> None:
		self.q.put(("log", text, tag))

	def _emit_rule(self) -> None:
		self._emit_log("─" * 68, "rule")

	def _log_header(self, title: str, ability: str) -> None:
		self._emit_log("", "normal")
		self._emit_rule()
		self._emit_log(f"■ {title}", "banner")
		self._emit_log(f"能力标签：{ability}", "ability")
		self._emit_rule()

	def _push_table(self, changed: list[str] | None = None) -> None:
		self._last_changed = list(changed or [])
		self.q.put(("table", self._load_table_rows(), self._last_changed))

	def _pump(self) -> None:
		# 确认对话框 wait_window 的嵌套事件循环会重复触发定时器，这里防止多条轮询链叠加
		if self._in_pump:
			return
		self._in_pump = True
		try:
			while True:
				self._handle(self.q.get_nowait())
		except queue.Empty:
			pass
		finally:
			self._in_pump = False
		self.root.after(50, self._pump)

	def _handle(self, item: tuple) -> None:
		kind = item[0]
		if kind == "log":
			self._log_line(item[1], item[2])
		elif kind == "status":
			self.status_var.set(item[1])
		elif kind == "table":
			self._refresh_table(item[1], item[2])
		elif kind == "confirm":
			self._handle_confirm(item[1], item[2], item[3])
		elif kind == "done":
			self._set_busy(False)
			self.status_var.set("就绪")
			if self._auto_export is not None:
				target, self._auto_export = self._auto_export, None
				self._write_export(target)

	def _handle_confirm(self, detail: str, ev: threading.Event, box: dict) -> None:
		self._log_line("[确认门] confirm_reschedule 是任务表唯一写入口，已弹出确认对话框（模型无法绕过）", "gate")
		for line in detail.splitlines():
			self._log_line("    " + line.strip(), "gate")
		ok = self._confirm_dialog(detail)
		self._log_line(f"[确认门] 用户选择：{'确认写入（y）' if ok else '取消（N）'}", "gate" if ok else "warn")
		box["ok"] = ok
		ev.set()

	def _confirm_dialog(self, detail: str) -> bool:
		dlg = tk.Toplevel(self.root)
		dlg.title("用户确认门 — 是否执行改期？")
		dlg.configure(bg="white")
		dlg.transient(self.root)
		dlg.resizable(False, False)
		box = tk.Frame(dlg, bg="white", padx=18, pady=14)
		box.pack(fill="both", expand=True)
		tk.Label(box, text="程序级确认门：confirm_reschedule 请求写入任务表", bg="white", fg=DARK,
		         font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
		tk.Label(box, text=detail, bg="#f4f7fa", fg="#1f3550", justify="left", anchor="w",
		         font=LOG_FONT, padx=10, pady=8, wraplength=520).pack(fill="x", pady=(10, 8))
		tk.Label(box, text="模型只能提出建议，不能绕过确认直接改数据；\n选择「取消」任务表保持原值，选择「确认写入」原子保存并回读核对。",
		         bg="white", fg="#6a7683", justify="left", font=UI_FONT).pack(anchor="w")
		result = {"ok": False}
		btns = tk.Frame(box, bg="white")
		btns.pack(fill="x", pady=(12, 0))

		def choose(ok: bool) -> None:
			result["ok"] = ok
			dlg.destroy()

		cancel_btn = tk.Button(btns, text="取消（N）", width=14, command=lambda: choose(False),
		                       font=UI_FONT, bg="#e9edf2", activebackground="#d8dee6", relief="flat", pady=5, cursor="hand2")
		cancel_btn.pack(side="right", padx=(8, 0))
		ok_btn = tk.Button(btns, text="确认写入（y）", width=14, command=lambda: choose(True),
		                   font=UI_FONT_B, bg=DARK, fg="white", activebackground=ACCENT, activeforeground="white",
		                   relief="flat", pady=5, cursor="hand2")
		ok_btn.pack(side="right")
		dlg.bind("<Escape>", lambda e: choose(False))
		dlg.protocol("WM_DELETE_WINDOW", lambda: choose(False))
		dlg.update_idletasks()
		x = self.root.winfo_rootx() + (self.root.winfo_width() - dlg.winfo_width()) // 2
		y = self.root.winfo_rooty() + (self.root.winfo_height() - dlg.winfo_height()) // 3
		dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
		cancel_btn.focus_set()
		dlg.grab_set()
		self.root.wait_window(dlg)
		return result["ok"]

	def _show_help(self) -> None:
		"""评审导读弹窗：实验内容 / 预期结果 / 使用说明 / 评分材料对应。"""
		dlg = tk.Toplevel(self.root)
		dlg.title("实验说明 — 会议任务跟踪智能体（评审导读）")
		dlg.configure(bg="white")
		dlg.transient(self.root)
		w = min(920, self.root.winfo_screenwidth() - 120)
		h = min(760, self.root.winfo_screenheight() - 120)
		box = tk.Frame(dlg, bg="white", padx=20, pady=14)
		box.pack(fill="both", expand=True)
		tk.Label(box, text="会议任务跟踪智能体 · 实验说明（评审导读）", bg="white", fg=DARK,
		         font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
		tk.Label(box, text="按顺序阅读约 1 分钟：实验内容 → 预期结果 → 使用说明 → 评分材料；关闭后点左侧「▶ 一键全流程演示」自动跑完并核对。",
		         bg="white", fg="#6a7683", font=UI_FONT).pack(anchor="w", pady=(2, 8))
		btns = tk.Frame(box, bg="white")
		btns.pack(side="bottom", fill="x", pady=(12, 0))
		close_btn = tk.Button(btns, text="关闭（Esc）", width=14, command=dlg.destroy, font=UI_FONT_B,
		                      bg=DARK, fg="white", activebackground=ACCENT, activeforeground="white",
		                      relief="flat", pady=5, cursor="hand2")
		close_btn.pack(side="right")
		txt_frame = tk.Frame(box, bg=BORDER, bd=1, relief="solid")
		txt_frame.pack(fill="both", expand=True)
		text = tk.Text(txt_frame, wrap="word", bg="#f9fbfd", fg="#1f2933", font=LOG_FONT, relief="flat",
		               height=10, padx=14, pady=10, spacing1=2, spacing3=2)
		scroll = ttk.Scrollbar(txt_frame, orient="vertical", command=text.yview)
		text.configure(yscrollcommand=scroll.set)
		scroll.pack(side="right", fill="y")
		text.pack(side="left", fill="both", expand=True)
		text.tag_configure("h", foreground=DARK, font=("Microsoft YaHei UI", 11, "bold"), spacing1=8, spacing3=2)
		text.tag_configure("n", foreground="#1f2933", lmargin1=4, lmargin2=4)
		for title, lines in HELP_SECTIONS:
			text.insert("end", title + "\n", "h")
			for line in lines:
				text.insert("end", line + "\n", "n")
			text.insert("end", "\n", "n")
		text.configure(state="disabled")
		dlg.bind("<Escape>", lambda e: dlg.destroy())
		dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
		x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
		y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2
		dlg.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
		close_btn.focus_set()
		dlg.grab_set()
		self.root.wait_window(dlg)

	def _set_busy(self, busy: bool) -> None:
		self.busy = busy
		for btn in self.action_buttons:
			btn.configure(state="disabled" if busy else "normal")

	def _start(self, job, label: str) -> None:
		if self.busy:
			return
		self._last_changed = []
		self._set_busy(True)
		self.status_var.set(f"正在执行：{label} …")

		def runner() -> None:
			try:
				job()
			except Exception as e:  # 界面里要看得到出错原因，不能只吞掉
				self._emit_log(f"[错误] {type(e).__name__}: {e}", "err")
				self._emit_log("请检查 config.yaml、环境变量 DEEPSEEK_API_KEY 与网络后重试。", "dim")
				self._emit_log(traceback.format_exc().strip().splitlines()[-1], "dim")
			finally:
				self._push_table(self._last_changed)
				self.q.put(("done",))

		threading.Thread(target=runner, daemon=True).start()

	# ---- 界面事件（主线程）：把输入读成普通值再交给 worker ----

	def _parse_today(self) -> date | None:
		raw = self.today_var.get().strip()
		try:
			return date.fromisoformat(raw)
		except ValueError:
			messagebox.showerror("日期格式错误", "锚点日期需为 YYYY-MM-DD，例如 2026-12-22。")
			return None

	def _on_close(self) -> None:
		if self.busy and not messagebox.askyesno("退出", "演示任务仍在运行，确定退出？", icon="warning", default="no"):
			return
		self.root.destroy()

	def _on_demo(self, auto: bool = False) -> None:
		if self.busy:
			return
		today = self._parse_today()
		if today is None:
			return
		if not auto:
			msg = ("一键全流程演示会自动执行：\n"
			       "  1) 恢复初始基线任务表 data/task_table.json（A01~A04）\n"
			       "  2) 重置会话记忆 data/sessions/office.json\n"
			       "  3) 导入推进会纪要（取消）→ 再次导入（确认并新增）→ 重复导入（防重）\n\n"
			       "这会覆盖本地任务表，是否继续？")
			if not messagebox.askyesno("一键全流程演示", msg, icon="warning", default="no"):
				self._log_line("已取消一键演示。", "dim")
				return
		self._start(lambda: self._do_demo(today), "一键全流程演示")

	def _on_pick_file(self) -> None:
		path = filedialog.askopenfilename(title="选择项目推进会纪要", filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")])
		if not path:
			return
		content = Path(path).read_text(encoding="utf-8")
		self.minutes_text.delete("1.0", "end")
		self.minutes_text.insert("1.0", content)
		self._log_line(f"已载入纪要文件：{path}（点「处理这篇纪要」开始处理）", "dim")

	def _on_import_sample(self) -> None:
		if self.busy:
			return
		today = self._parse_today()
		if today is None:
			return
		text = (self.prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
		self.minutes_text.delete("1.0", "end")
		self.minutes_text.insert("1.0", text)
		self._start(lambda: self._do_minutes(
			"导入项目推进会纪要（真实确认门）",
			"感知（整篇分拣）+ 思考（改期工具循环）+ 行动（确认门/写入）+ 记忆（指纹与编号）",
			text, today, mode="interactive",
		), "导入样例推进会纪要")

	def _on_process_text(self) -> None:
		if self.busy:
			return
		today = self._parse_today()
		if today is None:
			return
		text = self.minutes_text.get("1.0", "end").strip()
		if not text:
			messagebox.showinfo("会议纪要", "请先粘贴或导入一篇会议纪要。")
			return
		self._start(lambda: self._do_minutes(
			"处理输入的推进会纪要（真实确认门）",
			"感知（整篇分拣）+ 思考（改期工具循环）+ 行动（确认门/写入）+ 记忆（指纹与编号）",
			text, today, mode="interactive",
		), "处理这篇纪要")

	def _on_dedup(self) -> None:
		if self.busy:
			return
		today = self._parse_today()
		if today is None:
			return
		text = (self.prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
		self._start(lambda: self._do_minutes(
			"同一篇推进会纪要再次导入（防重演示）",
			"记忆（纪要内容指纹判重）",
			text, today, mode="confirm",
		), "同一纪要再次导入")

	def _on_same_name(self) -> None:
		if self.busy:
			return
		self._start(self._do_same_name, "同名任务追问")

	def _on_write_fail(self) -> None:
		if self.busy:
			return
		self._start(self._do_write_fail, "写入失败异常分支")

	def _on_reset_table(self) -> None:
		if self.busy:
			return
		if not messagebox.askyesno("重置任务表", "将清空 data/task_table.json 里的全部任务与防重指纹，\n此操作不可撤销。是否继续？",
		                           icon="warning", default="no"):
			return
		TaskStore(self.prj / "data" / "task_table.json").save(TaskTable())
		self._refresh_table([], [])
		self._log_line("已重置任务表：data/task_table.json 清空为 0 条任务。", "warn")

	def _on_clear_log(self) -> None:
		if self.busy:
			return
		if not messagebox.askyesno("清空过程记录", "将清空窗口中的过程记录文字（不影响任务表）。是否继续？",
		                           icon="warning", default="no"):
			return
		self.log.configure(state="normal")
		self.log.delete("1.0", "end")
		self.log.configure(state="disabled")

	def _on_export_log(self) -> None:
		if self.busy:
			return
		path = filedialog.asksaveasfilename(title="导出过程记录", defaultextension=".txt",
		                                     initialfile="MeetingTask-演示过程记录.txt",
		                                     filetypes=[("文本文件", "*.txt")])
		if not path:
			return
		self._write_export(Path(path))
		self._log_line(f"过程记录已导出：{path}", "dim")

	def _write_export(self, path: Path) -> None:
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(self.log.get("1.0", "end-1c") + "\n", encoding="utf-8")

	# ---- 以下在工作线程里执行：只做业务 + 往队列放事件 ----

	def _cfg(self) -> Config:
		return Config.from_yaml(self.prj / "config.yaml")

	def _on_tool_event(self, msg: str) -> None:
		text = msg.replace("🔧", "[调用工具]").replace("📦 返回:", "[返回]").replace("📦", "[返回]")
		if "[回合" in text:
			tag = "round"
		elif "[调用工具]" in text:
			tag = "tool"
		elif "[返回]" in text:
			tag = "result"
		else:
			tag = "normal"
		self._emit_log(text, tag)

	def _gui_confirmer(self):
		"""窗口版确认门：工作线程发事件给主线程弹对话框，再等用户选择结果。"""
		def confirm(detail: str) -> bool:
			ev = threading.Event()
			box: dict = {}
			self.q.put(("confirm", detail, ev, box))
			ev.wait()
			return bool(box.get("ok"))
		return confirm

	def _auto_confirmer(self, approve: bool):
		"""自动演示分支：不弹窗，直接把选择写进日志（与 CLI demo 固定取消 / 确认一致）。"""
		def confirm(detail: str) -> bool:
			self._emit_log("[确认门] confirm_reschedule 请求写入，变更明细：", "gate")
			for line in detail.splitlines():
				self._emit_log("    " + line.strip(), "gate")
			label = "确认写入（y）" if approve else "取消（N）"
			self._emit_log(f"[确认门] {label}（自动演示固定选择）", "gate")
			return approve
		return confirm

	def _do_minutes(self, title: str, ability: str, text: str, today: date, mode: str = "interactive") -> dict:
		store = TaskStore(self.prj / "data" / "task_table.json")
		before = {t.task_id: (t.name, t.due.isoformat()) for t in store.load().tasks}
		self._log_header(title, ability)
		self._emit_log("输入会议纪要原文（整篇导入，自动分拣改期与新任务、忽略讨论意见）：", "sub")
		for line in text.strip().splitlines():
			if line.strip():
				self._emit_log("    │ " + line, "input")
		self._emit_log(f"锚点日期（--today）：{today.isoformat()}（换算“本周三 / 本周五”的基准）", "dim")
		if mode == "cancel":
			confirmer = self._auto_confirmer(False)
		elif mode == "confirm":
			confirmer = self._auto_confirmer(True)
		else:
			confirmer = self._gui_confirmer()
		result = process_minutes(
			text, today, confirmer,
			on_log=lambda m: self._emit_log(m, "normal"),
			on_event=self._on_tool_event,
			store=store,
		)
		after_rows = {t.task_id: (t.name, t.due.isoformat()) for t in store.load().tasks}
		changed = [k for k in after_rows if k not in before or before[k][1] != after_rows[k][1]]
		self._push_table(changed)
		if result["status"] == "duplicate":
			self._emit_log("回读核对：纪要指纹已存在，任务表未发生任何变化（防重通过）。", "warn")
		elif result["status"] == "cancelled":
			same = before == after_rows
			self._emit_log("回读核对：任务表保持导入前原值（新任务未入库、指纹未记录），" + ("核对通过。" if same else "存在差异，请检查！"), "ok" if same else "err")
		else:
			self._emit_log("回读核对（从任务表文件重新读取）：", "ok")
			for tid in sorted(after_rows):
				name, due = after_rows[tid]
				if tid not in before:
					self._emit_log(f"    {tid} {name}：新增任务，截止 {due}（下方任务表已高亮）", "ok")
				elif before[tid][1] != due:
					self._emit_log(f"    {tid} {name}：{before[tid][1]} → {due}（下方任务表已高亮）", "ok")
				else:
					self._emit_log(f"    {tid} {name}：保持 {due}", "dim")
		self._emit_log("记忆：改期对话已由 ConversationMemory 落盘到 data/sessions/office.json，已处理的纪要指纹记录在任务表中。", "dim")
		return result

	def _do_demo(self, today: date) -> None:
		prj = self.prj
		self._log_header("一键全流程演示（对应实验报告 3.2 / 3.3）",
		                 "感知 → 思考 → 行动 → 记忆；三步：导入取消 → 再次导入确认 → 重复导入防重")
		self._emit_log("演示计划：先把任务表恢复为软件版本基线 A01~A04，再导入推进会纪要：步骤 1 选【取消】，步骤 2 选【确认写入】，步骤 3 再次导入验证防重。", "normal")
		store = TaskStore(prj / "data" / "task_table.json")
		store.save(baseline_table())
		session = prj / "data" / "sessions" / "office.json"
		if session.exists():
			session.unlink()
		self._emit_log("已恢复基线任务表（A01~A04）并清空指纹，重置会话记忆 data/sessions/office.json（保证演示结果可复现）", "warn")
		self._push_table()

		sample_text = (prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
		self._do_minutes("步骤 1 / 3 · 导入推进会纪要 → 确认门选择【取消】（整批不落盘）",
		                 "感知（整篇分拣）+ 思考（依赖冲突检查）+ 行动（确认门取消分支、批次原子）",
		                 sample_text, today, mode="cancel")
		self._do_minutes("步骤 2 / 3 · 再次导入同一篇纪要 → 确认门选择【确认写入】",
		                 "行动（确认写入、下游顺延、新任务入库）+ 记忆（指纹记录、会话落盘）",
		                 sample_text, today, mode="confirm")
		self._do_minutes("步骤 3 / 3 · 第三次导入同一篇纪要 → 指纹防重跳过",
		                 "记忆（纪要内容指纹判重）",
		                 sample_text, today, mode="confirm")

		final = {t.task_id: t.due.isoformat() for t in store.load().tasks}
		expect = {"A01": "2026-12-25", "A02": "2026-12-28", "A03": "2026-12-29", "A04": "2026-12-25", "A05": "2026-12-30"}
		ok = final == expect and len(store.load().tasks) == 5
		self._emit_log("")
		self._emit_log("■ 演示结束 · 结果核对", "banner")
		self._emit_log(f"    最终任务表期限：{json.dumps(final, ensure_ascii=False)}", "sub")
		self._emit_log("    A01 需求冻结 12-23 → 12-25；A02 联调顺延至下周一 12-28；A03 回归测试被链式顺延至 12-29；A04 不变；新增 A05 灰度发布观察 12-30（依赖 A03）", "ok")
		self._emit_log("    与实验报告 3.2 / 3.3 结果" + ("一致（核对通过）" if ok else "不一致，请检查上面的过程记录"), "ok" if ok else "err")
		self._push_table(["A01", "A02", "A03", "A05"])  # 保留变更行高亮，与核对文字对应

	def _do_same_name(self) -> None:
		prj = self.prj
		self._log_header("异常分支 A · 同名任务｜按名称查询 → 追问编号，不覆盖记录",
		                 "思考（工具调用与追问）+ 异常处理")
		self._emit_log("说明：使用临时任务表（不调用大模型记忆），不改动主任务表 data/task_table.json。", "dim")
		tmp = Path(tempfile.mkdtemp(prefix="meetingtask_gui_"))
		try:
			store = TaskStore(tmp / "task_table.json")
			minutes = (prj / "data" / "test_minutes_two_same_name.txt").read_text(encoding="utf-8")
			extracted = [
				{"name": "联调环境修复", "owner": "郑凯", "due": "2026-12-24", "depends_on_names": []},
				{"name": "联调环境修复", "owner": "高翔", "due": "2026-12-25", "depends_on_names": []},
			]
			_, added, _ = store.add_from_minutes(minutes, extracted)
			self._emit_log(f"临时任务表入库 2 条同名任务：{'、'.join(added)}（联调环境修复：郑凯 2026-12-24 / 高翔 2026-12-25）", "sub")
			self._emit_log("请求（只提任务名、不带编号）：请把联调环境修复改到 2026-12-28", "sub")
			llm, tool_llm, pm = _build_clients(self._cfg())
			agent = OfficeAgent(llm, tool_llm, pm, store, memory=None, on_event=self._on_tool_event)
			reply = agent.ask("请把联调环境修复改到 2026-12-28")
			self._emit_log("智能体回复：", "sub")
			self._emit_log(f"    {reply}", "reply")
			after = {t.task_id: t.due.isoformat() for t in store.load().tasks}
			unchanged = after == {"A01": "2026-12-24", "A02": "2026-12-25"}
			self._emit_log(f"回读临时任务表：{json.dumps(after, ensure_ascii=False)}；"
			               + ("两条同名记录均未被覆盖（核对通过）" if unchanged else "记录发生变化，请检查"), "ok" if unchanged else "err")
		finally:
			shutil.rmtree(tmp, ignore_errors=True)

	def _do_write_fail(self) -> None:
		prj = self.prj
		self._log_header("异常分支 B · 写入失败｜任务表只读 → 如实报告，不留部分更新",
		                 "行动（确认门 + 原子写入的失败分支）")
		self._emit_log("说明：使用临时任务表，不调用大模型（直接验证 confirm_reschedule 写入口），不改动主任务表。", "dim")
		tmp = Path(tempfile.mkdtemp(prefix="meetingtask_gui_"))
		try:
			store = TaskStore(tmp / "task_table.json")
			store.save(baseline_table())
			before = {t.task_id: t.due.isoformat() for t in store.load().tasks}
			store._path.chmod(0o444)
			before_bytes = store._path.read_bytes()
			self._emit_log("已把临时任务表文件设为只读（模拟磁盘 / 权限导致的写入失败），当前期限：" + json.dumps(before, ensure_ascii=False), "sub")
			agent = OfficeAgent(None, None, None, store, memory=None, confirmer=self._auto_confirmer(True))
			result = agent._tool_confirm_reschedule("A01", "2026-12-25")
			self._emit_log("调用 confirm_reschedule（A01 → 2026-12-25）返回：", "sub")
			self._emit_log(f"    {result}", "warn")
			store._path.chmod(0o666)
			after = {t.task_id: t.due.isoformat() for t in store.load().tasks}
			same_bytes = store._path.read_bytes() == before_bytes
			ok = "写入失败" in result and after == before and same_bytes
			self._emit_log(f"回读核对：{json.dumps(after, ensure_ascii=False)}；原文件字节{'完全一致' if same_bytes else '发生变化'}；"
			               + ("A01/A02 均无部分更新（核对通过）" if ok else "结果异常，请检查"), "ok" if ok else "err")
		finally:
			try:
				store._path.chmod(0o666)
			except OSError:
				pass
			shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
	parser = argparse.ArgumentParser(description="会议任务跟踪智能体 实验演示客户端")
	parser.add_argument("--autorun", choices=["demo"], default=None, help="启动后自动执行一键全流程演示（截图/录屏用）")
	parser.add_argument("--export", default=None, help="--autorun 结束后把过程记录导出到该文件")
	args = parser.parse_args()
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(errors="replace")
	try:  # 高分屏下字体清晰（失败不影响运行）
		import ctypes
		ctypes.windll.shcore.SetProcessDpiAwareness(1)
	except Exception:
		pass
	root = tk.Tk()
	DemoApp(root, autorun=args.autorun == "demo", export_path=args.export)
	root.mainloop()


if __name__ == "__main__":
	main()
