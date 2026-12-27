# 修改记录

## [未发布]

### 新增
- 实验演示客户端 `src/gui.py`（Tkinter，仅用标准库，不新增依赖）：左侧「一键全流程演示」+ ①→⑤ 分步按钮，右侧过程记录（步骤 · 能力标签 · 工具调用 · 确认门 · 回读）、当前任务表（变更行高亮）与请求输入框；改期请求弹「用户确认门」对话框，与 CLI 语义一致
- `python src/gui.py --autorun demo --export <文件>`：自动跑完整演示并导出过程记录（用于截图 / 运行记录）
- 运行记录 `docs/run-records/05-客户端演示全流程（一键演示-取消-确认-防重+结果核对）.txt`，截图 `docs/screenshots/gui.png`、`gui-gate.png`

### 变更
- `OfficeAgent` 新增可选参数 `on_event` 过程日志回调（不传时仍打印到终端，CLI 行为不变）；`src/main.py` 的 `_build_agent` 透传该参数

## [1.0.0] - 2026-12-25

### 新增
- 纪要任务入库：LLM 结构化提取（只提取会议决议），编号顺次分配 A01、A02……，同一份纪要重复输入防重只留一条记录
- 改期处理：按编号/名称查询任务、依赖日期冲突检查（`propose` 函数 + 下游递归顺延）、用户确认门、原子写入并回读核对
- 异常分支：同名任务多条时追问任务编号不覆盖记录；写入失败如实报告不留部分更新
- CLI 入口 src/main.py：init / ask / status / demo 四个子命令
- 自动测试 tests/run_tests.py：老师 4.5 五个测试用例 + 防重 + 反例，33 项断言
- 沿用 ch06-review-agent 的 inherit 框架（llm / memory / prompt / utils）与 config 结构
