"""办公智能体主编排器 — 感知 / 思考 / 行动 / 记忆 四环节的落地。

职责（老师 2.1 的四环节 + 4.2 的处理流程）：
  - 感知：接收用户的会议纪要与改期请求文本
  - 思考：用 LLM + 工具调用（Function Calling）决定查哪条任务、要不要改期
  - 行动：调用注册工具完成 查询 → 冲突检查 → 确认 → 保存 → 回读
  - 记忆：ConversationMemory 保存对话上下文；任务编号留在任务表里供下次查询

安全边界（本项目的独立实现重点）：
  confirm_reschedule 是唯一能写任务表的工具，它内部自带"用户确认门"——
  程序先把变更明细展示给用户、拿到肯定答复才写入；
  模型（LLM）只能提出建议，永远不能绕过确认直接改数据。
"""

from __future__ import annotations

import json
from datetime import date
from typing import Callable

from openai.types.chat import (
	ChatCompletionAssistantMessageParam,
	ChatCompletionMessageFunctionToolCallParam,
	ChatCompletionMessageParam,
	ChatCompletionToolMessageParam,
	ChatCompletionUserMessageParam,
)

from inherit.llm.client import LLMClient
from inherit.llm.tool_client import ToolLLMClient
from inherit.llm.tool_registry import ToolDef, ToolRegistry
from inherit.memory.conversation_memory import ConversationMemory
from inherit.prompt.prompt_manager import PromptManager
from tools.task_store import AmbiguousTaskError, TaskStore
from tools.workday import next_workday, parse_date
from agents.office.task_planner import plan_reschedule


class OfficeAgent:
	"""会议任务跟踪智能体：一个带工具调用的 ReAct 循环 + 程序级确认门。"""


	def __init__(
			self,
			llm: LLMClient,
			tool_llm: ToolLLMClient,
			pm: PromptManager,
			store: TaskStore,
			memory: ConversationMemory | None = None,
			confirmer: Callable[[str], bool] | None = None,
			today: date | None = None,
			on_event: Callable[[str], None] | None = None,
	) -> None:
		"""
		Args:
			llm:      普通对话客户端（记忆压缩用）。
			tool_llm: 带 Function Calling 的客户端（工具循环用）。
			pm:       提示词管理器。
			store:    任务表存储。
			memory:   对话记忆（可不传，便于单测）。
			confirmer: 确认函数，入参是展示给用户的变更明细，返回是否确认；
			           默认弹交互式 y/N 提示（测试可注入假确认器）。
			today:    "今天"的锚点日期，用于提示词里解析"本周五"这类相对说法；
			           默认取系统当天。
			on_event: 过程日志回调（GUI 用来把工具调用记录显示在窗口里）；
			           不传时打印到终端，CLI 行为不变。
		"""
		self._llm = llm
		self._tool_llm = tool_llm
		self._pm = pm
		self._store = store
		self._memory = memory
		self._confirmer = confirmer or _interactive_confirm
		self._today = today or date.today()
		self._on_event = on_event
		self._registry = self._build_registry()


	def _emit(self, msg: str) -> None:
		"""输出一条过程日志：默认打印到终端，注入 on_event 时交给回调。"""
		if self._on_event is not None:
			self._on_event(msg)
		else:
			print(msg)


	# ---- 工具定义（注册给 LLM 的 Function Calling）----

	def _build_registry(self) -> ToolRegistry:
		"""把业务工具注册进 ToolRegistry（课程框架的工具注册方式）。"""
		registry = ToolRegistry()
		registry.register(ToolDef(
			name="list_tasks",
			description="查看任务表中的全部任务（编号、名称、负责人、截止日期、依赖）",
			parameters={},
			func=self._tool_list_tasks,
		))
		registry.register(ToolDef(
			name="query_task",
			description="按任务编号（如 A01）或任务名称查询单个任务",
			parameters={"ref": {"type": "string", "description": "任务编号或任务名称"}},
			required=["ref"],
			func=self._tool_query_task,
		))
		registry.register(ToolDef(
			name="next_workday",
			description="计算某个日期之后的下一个工作日（跳过周六周日）",
			parameters={"date_str": {"type": "string", "description": "日期，格式 YYYY-MM-DD"}},
			required=["date_str"],
			func=self._tool_next_workday,
		))
		registry.register(ToolDef(
			name="plan_reschedule",
			description="把某任务改到新日期，检查依赖它的任务是否日期冲突，给出建议变更（只建议不写入）",
			parameters={
				"task_id": {"type": "string", "description": "要改期的任务编号"},
				"new_due": {"type": "string", "description": "新截止日期，格式 YYYY-MM-DD"},
			},
			required=["task_id", "new_due"],
			func=self._tool_plan_reschedule,
		))
		registry.register(ToolDef(
			name="confirm_reschedule",
			description="执行改期：展示变更明细并请求用户确认，确认后才写入任务表并回读核对",
			parameters={
				"task_id": {"type": "string", "description": "要改期的任务编号"},
				"new_due": {"type": "string", "description": "新截止日期，格式 YYYY-MM-DD"},
			},
			required=["task_id", "new_due"],
			func=self._tool_confirm_reschedule,
		))
		return registry


	# ---- 工具实现（确定性程序逻辑）----

	def _tool_list_tasks(self) -> str:
		table = self._store.load()
		return table.model_dump_json(indent=2)

	def _tool_query_task(self, ref: str) -> str:
		"""按编号或名称查询；同名多条时返回追问提示（老师 4.5 用例 3）。"""
		table = self._store.load()
		rec = table.find(ref)
		if rec is not None:
			return rec.model_dump_json(indent=2)
		try:
			rec = self._store.find_by_name_or_raise(ref)
			return rec.model_dump_json(indent=2)
		except AmbiguousTaskError as e:
			return f"需要追问：{e}"  # 不猜、不覆盖，把编号问题抛回给用户
		except KeyError as e:
			return str(e)

	def _tool_next_workday(self, date_str: str) -> str:
		return next_workday(parse_date(date_str)).isoformat()

	def _tool_plan_reschedule(self, task_id: str, new_due: str) -> str:
		plan = plan_reschedule(self._store.load(), task_id, parse_date(new_due))
		return plan.model_dump_json(indent=2)

	def _tool_confirm_reschedule(self, task_id: str, new_due: str) -> str:
		"""唯一写入口：先算方案，再过用户确认门，确认后原子写入并回读。"""
		try:
			plan = plan_reschedule(self._store.load(), task_id, parse_date(new_due))
		except KeyError as e:
			return str(e)

		# 把变更明细摆出来给用户看（老师 4.2 步骤 04"展示两项日期变更"）
		lines = [f"  {c.task_id} {c.name}: {c.old_due} → {c.new_due}（{c.reason}）" for c in plan.changes]
		detail = "拟执行的日期变更：\n" + "\n".join(lines)

		if not self._confirmer(detail):
			return "用户取消改期：任务表保持原值，未做任何修改。"

		changes = [{"task_id": c.task_id, "new_due": c.new_due.isoformat()} for c in plan.changes]
		try:
			table = self._store.update_dates(changes)  # 原子写入 + 自动回读
		except Exception as e:  # 写入失败必须如实报告，不留部分更新
			return f"写入失败：{type(e).__name__}: {e}。任务表未修改。"
		snapshot = {t.task_id: t.due.isoformat() for t in table.tasks}
		return "改期已保存并回读核对。当前任务表期限：" + json.dumps(snapshot, ensure_ascii=False)


	# ---- ReAct 主循环（感知 → 思考/行动 → 记忆）----

	def ask(self, request: str, max_rounds: int = 8) -> str:
		"""处理一条用户请求（如改期请求），返回智能体的最终回复。

		循环过程：LLM 决定调用哪个工具 → 程序执行工具 → 结果喂回 LLM，
		直到 LLM 给出文字回复或达到最大轮数。每一步工具调用都打印出来，
		作为报告里"工具调用记录"的运行证据。
		"""
		system = self._pm.render(
			"agents/office/office_agent/system.j2",
			today=self._today.isoformat(),
		)
		messages: list[ChatCompletionMessageParam] = [{"role": "system", "content": system}]
		if self._memory is not None:
			messages.extend(self._memory.get_messages())  # 记忆：带上历史对话与摘要
		messages.append(ChatCompletionUserMessageParam(role="user", content=request))

		tools_schema = [t.to_openai_tool() for t in self._registry.list()]
		final: str | None = None
		last_tool_result: str = ""
		for round_no in range(1, max_rounds + 1):
			content, tool_calls = self._tool_llm.chat_with_tools(messages, tools_schema)
			if not tool_calls:
				final = content or ""
				break

			self._emit(f"  [回合 {round_no}] 模型请求调用 {len(tool_calls)} 个工具")
			assistant_calls: list[ChatCompletionMessageFunctionToolCallParam] = []
			results: list[tuple[str, str]] = []
			for tc in tool_calls:
				fn_name = tc.function.name
				try:
					fn_args = json.loads(tc.function.arguments or "{}")
				except json.JSONDecodeError:
					fn_args = {}
				self._emit(f"    🔧 {fn_name}({json.dumps(fn_args, ensure_ascii=False)})")
				result = self._registry.execute(fn_name, **fn_args)
				self._emit(f"    📦 返回: {result[:200]}")
				last_tool_result = result
				assistant_calls.append(ChatCompletionMessageFunctionToolCallParam(
					id=tc.id, type="function",
					function={"name": fn_name, "arguments": tc.function.arguments},
				))
				results.append((tc.id, result))

			messages.append(ChatCompletionAssistantMessageParam(
				role="assistant", content=content, tool_calls=assistant_calls,
			))
			for call_id, result in results:
				messages.append(ChatCompletionToolMessageParam(
					role="tool", tool_call_id=call_id, content=result,
				))

		if final is None or not final.strip():
			# 模型有时执行完工具就不再说话，用最后一条工具结果兜底，避免空白回复
			final = f"（工具执行完毕）最后结果：{last_tool_result}" if last_tool_result else "（达到最大工具轮数，未生成最终回复）"

		if self._memory is not None:
			self._memory.record_turn(request, final)  # 记忆：落盘本轮对话
		return final


def _interactive_confirm(detail: str) -> bool:
	"""默认确认器：把变更明细打印出来，读 y/N。除 y 外一律视为取消。"""
	print(detail)
	answer = input("  确认执行以上改期？(y/N): ").strip().lower()
	return answer == "y"
