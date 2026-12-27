# 会议任务跟踪智能体（MeetingTask）

面向项目组周会场景的会议任务跟踪智能体：把会议纪要中的决议提取成任务表，处理改期请求，自动检查"审校须在初稿之后"这类依赖日期冲突，经用户确认后保存并回读核对。

## 功能与项目目录

核心功能（对应智能体的感知 / 思考 / 行动 / 记忆四个环节）：

1. **纪要入库（感知）**：LLM 从会议纪要提取任务（负责人、期限、依赖），只提取"会议决议"，讨论意见不算任务；同一份纪要重复输入只保留一条记录。
2. **改期处理（思考 + 行动）**：按任务编号或名称查询任务；对改期请求做依赖冲突检查（如审校日期不早于初稿后一工作日）；给出建议变更；**用户确认后**才写入任务表并回读核对，取消则保持原值。
3. **异常分支**：同名任务多条时追问任务编号、不覆盖记录；写入失败时如实报告、不留部分更新。
4. **记忆**：任务编号保留在任务表中供下次查询；对话上下文由 ConversationMemory 持久化到 `data/sessions/`。

```
MeetingTask/
  README.md                # 本文件
  CHANGELOG.md             # 修改记录
  requirements.txt         # Python 依赖清单
  config.yaml.example      # 配置样例（复制为 config.yaml 后使用，真实配置不提交）
  .gitignore
  prompts/                 # 提示词模板（Jinja2）
    agents/office/task_extractor/   # 纪要任务提取提示词
    agents/office/office_agent/     # 主智能体提示词
    memory/conversation/            # 记忆压缩提示词（沿用课程框架）
  data/
    sample_meeting.txt              # 示例会议纪要（脱敏）
    sample_reschedule.txt           # 示例改期请求
    test_minutes_two_same_name.txt  # 同名任务测试夹具
  docs/screenshots/                 # 运行截图（run.png 终端 / gui.png 客户端 / gui-gate.png 确认门）
  docs/run-records/                 # 运行记录（01-04 CLI，05 客户端演示）
  src/
    main.py                 # 程序入口（CLI）
    gui.py                  # 实验演示客户端（Tkinter，只用标准库）
    config.py               # 配置加载
    agents/office/
      task_extractor.py     # 纪要任务提取（LLM 结构化输出）
      task_planner.py       # 改期冲突检查与建议（纯程序逻辑）
      office_agent.py       # 主编排：工具调用循环 + 用户确认门
    models/task.py          # 任务记录与任务表模型
    tools/
      task_store.py         # 任务表读写（JSON 持久化 + 原子写 + 防重）
      workday.py            # 工作日计算
    inherit/                # 沿用课程框架（llm / memory / prompt / utils）
  tests/run_tests.py        # 自动测试（33 项断言）
```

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
# 提取示例纪要任务入库
python src/main.py init data/sample_meeting.txt

# 处理改期请求（--today 锚定"本周X"的换算基准，便于复现）
python src/main.py ask "小林提出：把 A01 初稿从本周三改到本周五（2026-12-25）。请处理。" --today 2026-12-22

# 查看任务表
python src/main.py status

# 一键演示老师课堂案例全流程（入库 → 取消分支 → 确认分支 → 回读）
python src/main.py demo --today 2026-12-22
```

改期执行前程序会展示变更明细并要求 y/N 确认；`ask --yes` 可跳过交互（测试/演示用）。

### 实验演示客户端（可选，不新增依赖）

除命令行外，还提供一个 Tkinter 演示窗口 `src/gui.py`（只用 Python 标准库，业务逻辑复用 `office_agent` / `task_planner` / `task_store`，与 CLI 等价）：

```bash
# 打开演示窗口：左侧一键演示 / 分步按钮，右侧过程记录、当前任务表与请求输入
python src/gui.py

# 启动后自动跑一遍全流程演示（截图 / 录屏用），并把过程记录导出为文本
python src/gui.py --autorun demo --export out.txt
```

窗口逐步展示：① 导入纪要 → LLM 提取任务入库（新行高亮）→ ② 发起改期请求（弹出「用户确认门」对话框，可选取消 / 确认写入）→ ③ 再次导入同一纪要（防重跳过）→ ④⑤ 两个异常分支（同名任务追问编号、写入失败不留部分更新，用临时任务表运行不污染主表）。每个步骤都标注对应的智能体环节（感知 / 思考 / 行动 / 记忆）与验收标准，任务表实时刷新并高亮本次变更行，演示结束自动与预期结果核对。

## 示例输入与预期输出

**输入**（`data/sample_meeting.txt` 的决议部分）：小林 2026-12-23 交《项目需求初稿》；小周 2026-12-24 完成审校，审校须在初稿提交后进行；小吴 2026-12-25 完成测试环境准备（无依赖）。

**改期请求**：把 A01 初稿从本周三改到本周五（2026-12-25）。

**预期输出**：

- 提取入库：A01 初稿 / A02 审校（依赖 A01）/ A03 环境准备，讨论意见不提取；
- 冲突检查：A02 原定 2026-12-24 不晚于 A01 新日期，识别为冲突，建议 A02 顺延至 2026-12-28（下周一）；
- 用户取消：A01、A02 保持 2026-12-23 / 2026-12-24；
- 用户确认：A01 → 2026-12-25，A02 → 2026-12-28，回读后文件中确为新值。

## 测试方法和运行截图

自动测试（确定性断言，不调用 LLM，约 1 秒）：

```bash
python tests/run_tests.py
```

覆盖老师测试用例表的五个场景（改期冲突 / 同日冲突 / 同名追问 / 取消保持 / 写入失败），外加防重、"审校晚于初稿保持原日期"反例与工作日工具，共 33 项断言，全部通过。运行记录见仓库 `docs/run-records/`（01 自动测试、02 全流程演示、03 同名追问、04 防重、05 客户端演示），运行截图见 `docs/screenshots/`（`run.png` 终端、`gui.png` 演示客户端、`gui-gate.png` 确认门弹窗）。

## 课程代码复用与自主开发

| 模块 | 来源 | 说明 |
|---|---|---|
| `src/inherit/`（llm / memory / prompt / utils） | 沿用 ch06-review-agent | 模型客户端、工具调用框架（ToolRegistry / ToolLLMClient）、会话记忆、提示词管理，接口未改动 |
| `src/config.py`、`src/main.py` | 参考 ch06 适配 | 改为本项目的配置项与 CLI 子命令（init / ask / status / demo） |
| `src/agents/office/task_planner.py` | **自主开发** | 老师课堂案例 4.3 的 `propose` 函数 + 依赖冲突递归检查（改期牵连下游任务时逐层顺延） |
| `src/tools/task_store.py` | **自主开发** | 纪要防重指纹、编号分配、原子写入（写失败不留部分更新） |
| `src/agents/office/office_agent.py` | **自主开发** | 工具调用循环 + 程序级用户确认门（模型不能绕过确认直接改任务表） |
| `src/agents/office/task_extractor.py`、`prompts/` | **自主开发** | 纪要任务提取的结构化输出与提示词 |
| `src/gui.py` | **自主开发** | 实验演示客户端（Tkinter 标准库），过程记录 / 确认门弹窗 / 任务表高亮，业务逻辑与 CLI 一致 |
