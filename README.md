# 会议任务跟踪智能体（MeetingTask）

面向软件版本上线推进会的会议任务跟踪智能体：直接导入一整篇项目推进会纪要（或粘贴纪要文本），自动把决议分拣为「已有任务改期」与「新布置任务」，忽略讨论意见；改期自动检查下游依赖日期冲突、经用户确认后写入并顺延下游，新任务在改期全部生效后统一入库。

## 功能与项目目录

核心功能（对应智能体的感知 / 思考 / 行动 / 记忆四个环节）：

1. **整篇纪要导入与分拣（感知）**：LLM 结合当前任务表把纪要决议分成 `reschedule`（改期，给出任务编号与目标日期）与 `new`（新任务，含负责人、截止日期、依赖任务名），讨论意见与「不变」事项不进入任务表；同一份纪要重复导入时按内容指纹（SHA-256 前 16 位）整篇跳过。
2. **改期处理（思考 + 行动）**：改期项逐项交给 `OfficeAgent` 走工具调用循环（查询 → 冲突检查 → 确认写入），检查「下游任务截止日期须晚于上游」的依赖约束，下游原日期不晚于上游新日期时顺延至上游新日期的下一工作日（只沿下游传播，不冲突即截断，上游与无关任务不动）；**用户确认后**才原子写入并回读核对。
3. **批次原子与异常分支**：一篇纪要内任一改期被取消或未生效，整批中止——新任务不入库、纪要指纹不记录，任务表保持导入前原值；全部改期生效后才写入新任务并记录指纹。同名任务多条时追问任务编号、不覆盖记录；写入失败时如实报告、不留部分更新。
4. **记忆**：任务编号保留在任务表中供下次查询；对话上下文由 ConversationMemory 持久化到 `data/sessions/`；已处理纪要指纹持久化在任务表 `minutes_digests` 中。

```
MeetingTask/
  README.md                # 本文件
  启动客户端.bat           # Windows 双击启动演示客户端（等价于 python src/gui.py，可附参数）
  requirements.txt         # Python 依赖清单
  config.yaml.example      # 配置样例（复制为 config.yaml 后使用，真实配置不提交）
  .gitignore
  prompts/                 # 提示词模板（Jinja2）
    agents/office/task_extractor/   # 推进会纪要分拣提示词（reschedule / new / 忽略讨论）
    agents/office/office_agent/     # 主智能体提示词
    memory/conversation/            # 记忆压缩提示词（沿用课程框架）
  data/
    sample_meeting.txt              # 示例：V2.3 版本项目推进会纪要（含改期、新增、不变决议与讨论意见）
    sample_reschedule.txt           # 单条改期指令示例
    test_minutes_two_same_name.txt  # 同名任务测试夹具
  docs/screenshots/                 # 运行截图（run.png 终端 / gui.png 客户端 / gui-gate.png 确认门 / help.png 实验说明 / tests.png 自动测试）
  docs/run-records/                 # 运行记录（01 自动测试，02 演示全流程，03 同名追问，04 重复导入防重，05 客户端演示）
  src/
    main.py                 # CLI 入口 + process_minutes 整篇纪要编排（分拣、批次原子、防重）
    gui.py                  # 实验演示客户端（Tkinter，只用标准库；支持导入纪要文件与粘贴整篇处理）
    config.py               # 配置加载
    agents/office/
      task_extractor.py     # 纪要分拣器（LLM 输出 MinutesItem 结构化列表）
      task_planner.py       # 改期冲突检查与下游顺延建议（纯程序逻辑）
      office_agent.py       # 改期工具调用循环 + 用户确认门
    models/task.py          # 任务记录与任务表模型
    tools/
      task_store.py         # 任务表读写（JSON 持久化 + 原子写 + 指纹防重）
      workday.py            # 工作日计算
    inherit/                # 沿用课程框架（llm / memory / prompt / utils）
  tests/run_tests.py        # 自动测试（36 项确定性断言）
```

首次运行（`data/task_table.json` 尚不存在）时程序自动写入软件版本基线任务表，便于直接导入推进会纪要：

| 编号 | 任务名称 | 负责人 | 截止日期 | 依赖 |
|---|---|---|---|---|
| A01 | 版本需求冻结 | 方远 | 2026-12-23（周三） | — |
| A02 | 功能开发联调 | 郑凯 | 2026-12-24（周四） | A01 |
| A03 | 回归测试验收 | 何静 | 2026-12-25（周五） | A02 |
| A04 | 回滚预案准备 | 高翔 | 2026-12-25（周五） | — |

## Python 版本和依赖

- Python 3.10+（开发环境为 3.12）
- 依赖见 `requirements.txt`：openai、pydantic、pyyaml、jinja2、jsonschema、json-repair（与课程参考代码 ch06-review-agent 一致）

```bash
python -m pip install -r requirements.txt
```

## 配置与启动

1. 复制配置样例（Windows 手动复制改名即可）：

```bash
cp config.yaml.example config.yaml
```

2. 在 `config.yaml` 中配置模型接入。推荐把密钥放在环境变量里（示例默认 `DEEPSEEK_API_KEY`），配置文件中不写密钥明文；也可以直接把密钥填进 `api_key_env` 字段（程序取不到同名环境变量时会把该字段当密钥使用）。**真实 config.yaml 已被 .gitignore 排除，不要提交、不要打进 ZIP。**

3. 在项目根目录启动：

```bash
# 导入一篇项目推进会纪要（整篇分拣；改期弹 y/N 确认，确认后新任务入库）
python src/main.py meeting data/sample_meeting.txt --today 2026-12-22

# 自动确认改期（免交互，测试/演示用）
python src/main.py meeting data/sample_meeting.txt --today 2026-12-22 --yes

# 处理单条改期指令（如临时单独改期）
python src/main.py ask "把 A01 版本需求冻结从本周三改到本周五" --today 2026-12-22

# 查看任务表
python src/main.py status

# 一键演示：恢复基线 → 导入纪要选取消（整批不落盘）→ 再次导入选确认 → 第三次导入防重
python src/main.py demo --today 2026-12-22
```

### 实验演示客户端（可选，不新增依赖）

除命令行外，还提供 Tkinter 演示窗口 `src/gui.py`（只用 Python 标准库，业务逻辑与 CLI 共用 `process_minutes`、`office_agent`、`task_planner`、`task_store`）。Windows 下可直接双击根目录的 `启动客户端.bat`，等价于在项目根目录运行 `python src/gui.py`（参数原样透传）。

```bash
# 打开演示窗口
python src/gui.py

# 启动后自动跑一遍全流程演示（截图 / 录屏用），并把过程记录导出为文本
python src/gui.py --autorun demo --export out.txt
```

窗口输入方式与操作：

- 右下方「会议纪要输入」框预填了示例推进会纪要，可直接编辑/粘贴任意一篇整篇纪要，点「处理这篇纪要」；也可点「选择纪要文件…」导入 `.txt` 文件后再处理。
- 处理过程展示：整篇分拣结果（改期几项、新任务几项）→ 逐项改期弹出「用户确认门」对话框（可选取消/确认写入）→ 批次结果与新任务入库（新行/变更行高亮）→ 回读核对。
- 左侧分步按钮：① 导入样例推进会纪要（亲手点确认门）；② 同一纪要再次导入（防重跳过）；③ 同名任务追问编号、④ 写入失败不留部分更新（均用临时任务表运行，不污染主表）。
- 「▶ 一键全流程演示」：恢复基线任务表并重置会话记忆后，自动跑「取消分支 → 确认分支 → 重复导入防重」并自动核对预期结果。
- 窗口右上角「？ 实验说明」按钮提供评审导读弹窗（截图 `docs/screenshots/help.png`）。

## 示例输入与预期输出

**基线**：A01 版本需求冻结 2026-12-23；A02 功能开发联调 2026-12-24（依赖 A01）；A03 回归测试验收 2026-12-25（依赖 A02）；A04 回滚预案准备 2026-12-25（无依赖）。锚点日期 `--today 2026-12-22`（周二）。

**导入样例** `data/sample_meeting.txt`（V2.3 版本推进会纪要）的决议：
1. A01 版本需求冻结从本周三延到本周五（即 2026-12-25），后续联调与回归测试相应顺排；
2. 新增「灰度发布观察」：高翔负责，2026-12-30 前完成，依赖回归测试验收；
3. A04 回滚预案准备仍按原计划 2026-12-25 完成，不做调整（另有两条讨论意见不执行）。

**预期输出**：
- 取消分支（步骤 1 选取消）：改期未生效，整批中止；A01~A04 日期不变，「灰度发布观察」不入库、指纹不记录。
- 确认分支（步骤 2 选确认写入）：
  - A01：2026-12-23 → 2026-12-25；
  - A02（联调 12-24 ≤ 12-25）：顺延至 2026-12-28（下周一）；
  - A03（回归 12-25 ≤ A02 新日期 12-28）：链式顺延至 2026-12-29（周二）；
  - A04 无依赖保持 2026-12-25；
  - 新增 A05 灰度发布观察，截止 2026-12-30，依赖自动换算为 `["A03"]`（12-30 晚于 A03 新日期 12-29，不冲突）。最终共 5 条任务，指纹写入 `minutes_digests`。
- 防重（步骤 3 第三次导入同一篇）：指纹命中整篇跳过，任务表仍为上述 5 条。

## 测试方法和运行截图

自动测试（确定性断言，不调用 LLM，约 1 秒）：

```bash
python tests/run_tests.py
```

覆盖冲突顺延（含多级链式顺延与无依赖不动）、同日冲突、同名追问、取消保持、写入失败五个核心场景，外加防重、无冲突反例、确认分支回读与工作日工具，共 36 项断言。运行记录见 `docs/run-records/`，运行截图见 `docs/screenshots/`。

## 课程代码复用与自主开发

| 模块 | 来源 | 说明 |
|---|---|---|
| `src/inherit/`（llm / memory / prompt / utils） | 沿用 ch06-review-agent | 模型客户端、工具调用框架（ToolRegistry / ToolLLMClient）、会话记忆、提示词管理，接口未改动 |
| `src/config.py` | 参考 ch06 适配 | 本项目的模型与生成参数配置 |
| `src/main.py` | 参考 ch06 结构适配，编排自主设计 | CLI 子命令（meeting / ask / status / demo）、软件版本基线，以及 `process_minutes` 整篇纪要分拣与批次原子编排 |
| `src/agents/office/task_planner.py` | `propose` 单点函数沿用课程课件示例，其余自主开发 | 保留 `propose` 签名与逻辑（报告中已注明出处）；新增依赖下游逐层顺延检查 `plan_reschedule` |
| `src/tools/task_store.py` | 自主开发 | 纪要指纹防重、编号分配、依赖名换算、`os.replace` 原子写入 |
| `src/agents/office/office_agent.py` | 自主开发 | 工具调用循环 + 程序级用户确认门（模型不能绕过确认直接改任务表） |
| `src/agents/office/task_extractor.py`、`prompts/` | 自主开发 | 推进会纪要分拣（改期 / 新任务 / 忽略讨论）结构化输出与提示词 |
| `src/gui.py` | 自主开发 | 实验演示客户端（Tkinter 标准库）：纪要文件导入 / 整篇粘贴、过程记录、确认门弹窗、任务表高亮与实验说明 |
