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
from datetime import date, datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from agents.office.office_agent import OfficeAgent
from agents.office.task_extractor import TaskExtractor
from config import Config
from inherit.utils.path import get_prj_root
from main import _build_agent, _build_clients
from models.task import TaskTable
from tools.task_store import TaskStore

DEFAULT_TODAY = "2026-12-22"
DEFAULT_REQUEST = "小林提出：把 A01 初稿从本周三改到本周五（2026-12-25）。请处理。"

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
	"""标题栏显示版本号 + 最后修改时间（时间随源码文件自动取，不手写）。"""
	files = [Path(__file__).resolve(), Path(__file__).resolve().parent / "agents" / "office" / "office_agent.py"]
	ts = datetime.fromtimestamp(max(f.stat().st_mtime for f in files)).strftime("%Y-%m-%d %H:%M")
	return f"MeetingTask 会议任务跟踪智能体 v1.0.0 · 更新 {ts} · 实验演示客户端"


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
		tk.Label(header, text="会议任务跟踪智能体 · 实验演示", bg=DARK, fg="white",
		         font=("Microsoft YaHei UI", 15, "bold")).pack(side="left", padx=(16, 12))
		tk.Label(header, text="能力主线：感知 → 思考 → 行动 → 记忆    核心技术：工具调用 · 记忆机制 · 任务规划与分解",
		         bg=DARK, fg="#cfe0ef", font=UI_FONT).pack(side="left", pady=(6, 0))
		tk.Label(header, text="锚点日期 (--today)", bg=DARK, fg="#cfe0ef", font=UI_FONT).pack(side="right", padx=(0, 6))
		self.today_var = tk.StringVar(value=DEFAULT_TODAY)
		tk.Entry(header, textvariable=self.today_var, width=11, font=("Consolas", 10), justify="center",
		         relief="flat").pack(side="right", padx=(0, 14), ipady=3)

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
		tk.Label(inner, text="清空任务表后自动跑：入库 → 取消分支 →\n确认分支 → 再次入库防重",
		         bg=PANEL, fg="#7a8796", font=UI_FONT, justify="left", wraplength=270).pack(anchor="w", pady=(4, 0))

		section("分步演示")
		steps = [
			("① 感知｜导入示例纪要\n（LLM 提取任务入库）", self._on_init),
			("② 思考+行动｜发起改期请求\n（含确认门）", self._on_ask),
			("③ 记忆｜同一纪要再次导入\n（防重跳过）", self._on_dedup),
			("④ 异常｜同名任务追问编号\n（临时任务表）", self._on_same_name),
			("⑤ 异常｜写入失败不留部分更新\n（临时任务表）", self._on_write_fail),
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

		tk.Label(inner, text="改期请求会弹确认对话框：选「取消」不改任务表，\n选「确认写入」原子保存并回读核对。",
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
		                         height=6, style="Task.Treeview")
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

		# 自由请求输入
		input_row = tk.Frame(right, bg=BG)
		input_row.pack(fill="x")
		tk.Label(input_row, text="请求输入：", bg=BG, fg="#1f3550", font=UI_FONT_B).pack(side="left")
		self.request_var = tk.StringVar(value=DEFAULT_REQUEST)
		self.request_entry = tk.Entry(input_row, textvariable=self.request_var, font=UI_FONT, relief="solid", bd=1)
		self.request_entry.pack(side="left", fill="x", expand=True, padx=(2, 8), ipady=4)
		self.request_entry.bind("<Return>", lambda e: self._on_ask())
		send_btn = tk.Button(input_row, text="发送请求", command=self._on_ask, bg=DARK, fg="white",
		                     activebackground=ACCENT, activeforeground="white", font=UI_FONT_B, relief="flat",
		                     padx=14, pady=4, cursor="hand2")
		send_btn.pack(side="left")
		self.action_buttons.append(send_btn)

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
		self._log_line("欢迎使用会议任务跟踪智能体实验演示客户端。", "sub")
		self._log_line("使用方式：点左侧「一键全流程演示」自动跑完四步；或按 ①→⑤ 分步演示；也可在下方输入框改请求文案后点「发送请求」。", "normal")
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
			       "  1) 清空任务表 data/task_table.json\n"
			       "  2) 重置会话记忆 data/sessions/office.json\n"
			       "  3) 入库 → 取消分支 → 确认分支 → 再次入库（防重跳过）\n\n"
			       "这会覆盖本地任务表，是否继续？")
			if not messagebox.askyesno("一键全流程演示", msg, icon="warning", default="no"):
				self._log_line("已取消一键演示。", "dim")
				return
		self._start(lambda: self._do_demo(today), "一键全流程演示")

	def _on_init(self) -> None:
		if self.busy:
			return
		self._start(lambda: self._do_init(
			"步骤 1 · 感知｜会议纪要 → LLM 提取任务入库",
			"感知（纪要结构化提取）+ 记忆（任务编号写入任务表）",
			"本步对应：感知（会议纪要 → 结构化任务）+ 记忆（编号 A01… 持久化到任务表）。",
		), "导入示例纪要")

	def _on_dedup(self) -> None:
		if self.busy:
			return

		def job() -> None:
			if not self._load_table_rows():
				self._log_header("步骤 3 · 记忆｜同一份纪要再次导入（防重跳过）", "记忆（纪要指纹判重）")
				self._emit_log("任务表为空：请先执行「① 导入示例纪要」，再演示防重。", "warn")
				return
			self._do_init(
				"步骤 3 · 记忆｜同一份纪要再次导入（防重跳过）",
				"记忆（纪要内容指纹判重）",
				"本步对应验收标准 1：同一份纪要输入两次，任务表只保留一条对应记录。",
			)

		self._start(job, "防重入库")

	def _on_ask(self) -> None:
		if self.busy:
			return
		today = self._parse_today()
		if today is None:
			return
		request = self.request_var.get().strip() or DEFAULT_REQUEST
		self._start(lambda: self._do_ask(
			"步骤 2 · 思考 + 行动｜改期请求 → 工具调用 → 冲突检查 → 确认门",
			"思考（LLM 决策调用工具、依赖冲突检查）+ 行动（确认门、回读）+ 记忆（会话）",
			request, today, mode="interactive",
		), "处理改期请求")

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

	def _do_init(self, title: str, ability: str, footer: str) -> None:
		prj = self.prj
		minutes_path = prj / "data" / "sample_meeting.txt"
		text = minutes_path.read_text(encoding="utf-8")
		self._log_header(title, ability)
		self._emit_log("输入文件：data/sample_meeting.txt（脱敏周会纪要，原文如下）：", "sub")
		for line in text.strip().splitlines():
			self._emit_log("    │ " + line, "input")
		self._emit_log("正在调用大模型提取任务（只提取会议决议，讨论意见不算任务）…", "dim")
		llm, _, pm = _build_clients(self._cfg())
		result = TaskExtractor(llm, pm).extract(text)
		self._emit_log(f"LLM 提取到 {len(result.tasks)} 条任务：", "sub")
		for t in result.tasks:
			dep = f"（依赖：{'、'.join(t.depends_on_names)}）" if t.depends_on_names else ""
			self._emit_log(f"    - {t.name}｜负责人 {t.owner}｜截止 {t.due}{dep}", "normal")
		store = TaskStore(prj / "data" / "task_table.json")
		table, added, is_new = store.add_from_minutes(text, [t.model_dump() for t in result.tasks])
		if is_new:
			self._emit_log(f"已入库：本次新增 {len(added)} 条，分配编号 {'、'.join(added)}（下方任务表高亮新行）", "ok")
			self._push_table(added)
		else:
			self._emit_log(f"防重命中：该纪要指纹（SHA-256 前 16 位 {TaskStore.digest(text)}）已记录，按防重规则跳过；任务表仍为 {len(table.tasks)} 条", "warn")
			self._push_table()
		self._emit_log(footer, "dim")

	def _do_ask(self, title: str, ability: str, request: str, today: date, mode: str = "interactive") -> dict:
		store = TaskStore(self.prj / "data" / "task_table.json")
		before_tbl = store.load()
		before = {t.task_id: (t.name, t.due.isoformat()) for t in before_tbl.tasks}
		self._log_header(title, ability)
		if not before:
			self._emit_log("任务表为空：请先执行「① 导入示例纪要」（或点一键演示），再发起改期请求。", "warn")
			return {}
		self._emit_log(f"输入请求：{request}", "sub")
		self._emit_log(f"锚点日期（--today）：{today.isoformat()}（换算“本周三 / 本周五”的基准）", "dim")
		self._emit_log("进入 ReAct 工具调用循环：模型决定调用哪些工具 → 程序执行 → 结果喂回模型…", "dim")
		if mode == "cancel":
			confirmer = self._auto_confirmer(False)
		elif mode == "confirm":
			confirmer = self._auto_confirmer(True)
		else:
			confirmer = self._gui_confirmer()
		agent = _build_agent(self._cfg(), False, today, confirmer=confirmer, on_event=self._on_tool_event)
		reply = agent.ask(request)
		self._emit_log("智能体最终回复：", "sub")
		self._emit_log(f"    {reply}", "reply")
		after = {t.task_id: t.due.isoformat() for t in store.load().tasks}
		changed = [k for k in after if k in before and before[k][1] != after[k]]
		self._push_table(changed)
		if changed:
			self._emit_log("回读核对（任务表文件中的期限）：", "ok")
			for k in changed:
				self._emit_log(f"    {k} {before[k][0]}：{before[k][1]} → {after[k]}（已在下方任务表高亮）", "ok")
			self._emit_log(f"    当前全部期限：{json.dumps(after, ensure_ascii=False)}", "ok")
		else:
			self._emit_log(f"回读核对：任务表期限保持不变 {json.dumps(after, ensure_ascii=False)}（取消分支：未做任何修改）", "ok")
		self._emit_log("记忆：本轮对话已由 ConversationMemory 落盘到 data/sessions/office.json，下次请求可继续使用任务编号。", "dim")
		return after

	def _do_demo(self, today: date) -> None:
		prj = self.prj
		self._log_header("一键全流程演示（对应实验报告 3.2 / 3.3）",
		                 "感知 → 思考 → 行动 → 记忆；四步：入库 → 取消分支 → 确认分支 → 再次入库防重")
		self._emit_log("演示计划：步骤 1 感知入库；步骤 2 改期请求选【取消】；步骤 3 同一请求选【确认】；步骤 4 同一纪要再次导入验证防重。", "normal")
		store = TaskStore(prj / "data" / "task_table.json")
		store.save(TaskTable())
		session = prj / "data" / "sessions" / "office.json"
		if session.exists():
			session.unlink()
		self._emit_log("已清空任务表 data/task_table.json，并重置会话记忆 data/sessions/office.json（保证演示结果可复现）", "warn")
		self._push_table()

		self._do_init("步骤 1 / 4 · 感知｜会议纪要 → LLM 提取任务入库",
		              "感知（纪要结构化提取）+ 记忆（编号写入任务表）",
		              "本步对应：感知 + 记忆；任务编号 A01… 保留在任务表中供后续改期引用。")
		self._do_ask("步骤 2 / 4 · 思考 + 行动｜改期请求 → 用户选择【取消】（日期保持原值）",
		             "思考（工具调用决策、依赖冲突检查）+ 行动（确认门取消分支）",
		             DEFAULT_REQUEST, today, mode="cancel")
		self._do_ask("步骤 3 / 4 · 行动 + 记忆｜同一请求 → 用户选择【确认】→ 原子写入并回读核对",
		             "行动（确认门确认分支、原子写入、回读）+ 记忆（会话落盘）",
		             DEFAULT_REQUEST, today, mode="confirm")
		self._do_init("步骤 4 / 4 · 记忆 / 防重｜同一份纪要再次导入 → 防重跳过",
		              "记忆（纪要内容指纹判重）",
		              "本步对应验收标准 1：同一份纪要输入两次，任务表只保留一条对应记录。")

		final = {t.task_id: t.due.isoformat() for t in store.load().tasks}
		expect = {"A01": "2026-12-25", "A02": "2026-12-28", "A03": "2026-12-25"}
		ok = all(final.get(k) == v for k, v in expect.items())
		self._emit_log("")
		self._emit_log("■ 演示结束 · 结果核对", "banner")
		self._emit_log(f"    最终任务表期限：{json.dumps(final, ensure_ascii=False)}", "sub")
		self._emit_log("    A01 初稿 2026-12-23 → 2026-12-25；A02 审校因依赖冲突 2026-12-24 → 2026-12-28（下周一）；A03 无依赖保持 2026-12-25", "ok")
		self._emit_log("    与实验报告 3.2 / 3.3 结果" + ("一致（核对通过）" if ok else "不一致，请检查上面的过程记录"), "ok" if ok else "err")
		self._push_table(["A01", "A02"])  # 演示结束后保留改期两行的高亮，和核对文字对应

	def _do_same_name(self) -> None:
		prj = self.prj
		self._log_header("异常分支 A · 同名任务｜按名称查询 → 追问编号，不覆盖记录（老师 4.5 用例 3）",
		                 "思考（工具调用与追问）+ 异常处理")
		self._emit_log("说明：使用临时任务表与独立会话，不改动主任务表 data/task_table.json。", "dim")
		tmp = Path(tempfile.mkdtemp(prefix="meetingtask_gui_"))
		try:
			store = TaskStore(tmp / "task_table.json")
			minutes = (prj / "data" / "test_minutes_two_same_name.txt").read_text(encoding="utf-8")
			extracted = [
				{"name": "接口文档更新", "owner": "小郑", "due": "2026-12-24", "depends_on_names": []},
				{"name": "接口文档更新", "owner": "小王", "due": "2026-12-25", "depends_on_names": []},
			]
			_, added, _ = store.add_from_minutes(minutes, extracted)
			self._emit_log(f"临时任务表入库 2 条同名任务：{'、'.join(added)}（接口文档更新：小郑 2026-12-24 / 小王 2026-12-25）", "sub")
			self._emit_log("请求（只提任务名、不带编号）：请把接口文档更新改到 2026-12-28", "sub")
			llm, tool_llm, pm = _build_clients(self._cfg())
			agent = OfficeAgent(llm, tool_llm, pm, store, memory=None, on_event=self._on_tool_event)
			reply = agent.ask("请把接口文档更新改到 2026-12-28")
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
		self._log_header("异常分支 B · 写入失败｜任务表只读 → 如实报告，不留部分更新（老师 4.5 用例 5）",
		                 "行动（确认门 + 原子写入的失败分支）")
		self._emit_log("说明：使用临时任务表，不调用大模型（直接验证 confirm_reschedule 写入口），不改动主任务表。", "dim")
		tmp = Path(tempfile.mkdtemp(prefix="meetingtask_gui_"))
		try:
			store = TaskStore(tmp / "task_table.json")
			minutes = (prj / "data" / "sample_meeting.txt").read_text(encoding="utf-8")
			extracted = [
				{"name": "项目需求初稿", "owner": "小林", "due": "2026-12-23", "depends_on_names": []},
				{"name": "项目需求初稿审校", "owner": "小周", "due": "2026-12-24", "depends_on_names": ["项目需求初稿"]},
				{"name": "测试环境准备", "owner": "小吴", "due": "2026-12-25", "depends_on_names": []},
			]
			store.add_from_minutes(minutes, extracted)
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
