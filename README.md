# Pi + DeepSeek 表格任务评测环境

**团队版 2.3**　用同一个 Agent 跑组员各自设计的表格任务。每题标一个主能力和一个难度，程序按难度分配预算，按能力和难度汇总。仓库包含运行代码、配置、依赖清单、测试和使用说明。题库、评分器、账号和实验记录由各组员单独管理。

**统一使用 `python3 harness.py`。** 原来的 JSONL 可直接运行。需要 Agent 在实际工作簿中取数、追踪跨表公式或填回模板时，在题单中引用一份 `.xlsx`，详见[输入说明和示例](docs/xlsx.md)。每道题的工具由公开输入决定，同一题所有模型使用相同工具、预算和重试规则。

### 已经克隆过的组员如何更新

在仓库根目录执行下列命令。先结束当前评测，并保留原计划与运行目录。第一次安装请直接看[第 3 节](#3-安装和离线检查)。

```bash
git status --short
git pull --ff-only
source .venv/bin/activate
npm ci --ignore-scripts --no-audit --no-fund
python3 -m pip install -r requirements-xlsx.txt
git rev-parse HEAD
```

每个实验批次记录最后一行的提交号、计划的 `protocol_id` 与 `plan_id`。协议或工具有变动时重新冻结计划。遇到本地修改冲突时先保留自己的改动，避免强制覆盖。各人使用独立的本地凭据，题目和结果放在 Git 忽略的 `data/`、`private/`、`outputs/` 目录。

### 使用指南

| 你要做什么 | 从哪里开始 |
| --- | --- |
| 请 Codex 帮忙出题 | 先看下方五类分工，再复制[命题提示词](docs/authoring.md#给-codex-的命题提示词) |
| 接入自己的题库 | 按下方单行样例准备 `data/tasks.jsonl`，运行 `plan --team` 核对分布 |
| 负责跑实验 | 按第 3 节安装并模拟。确认预算后再执行第 4 节 |
| 汇总得分和失败原因 | 看第 5 节。[协议与参数](docs/protocol.md)和[拦截处理](docs/blocks.md)给出详细口径 |

## 1. 先定要考什么，再定难度

按**最能区分对错的操作**选主能力。给定空框架要求填指定位置，归入模板补全。已有账本要求吸收增量并保护历史，归入更新与维护。即使两题都要写公式，也能分清考察目标。

| 主能力 `capability` | 简单 `easy` | 中等 `medium` | 困难 `hard` |
| --- | --- | --- | --- |
| 模型构建 | 从单价、销量、成本建单期毛利表 | 按渠道联动退货、佣金和汇总利润 | 多期现金流联动产能上限、资金底线和情景变化 |
| 模板补全 | 按给定规则补一列空格 | 按主键关联乱序资料，补多处空格 | 按版本优先级消解重复记录，区分应填、应空和锁定区域 |
| 审计修复 | 定位并纠正一处错引 | 区分根因与连带异常，修复源头 | 找出总额互相抵销的错账，限制误改范围 |
| 更新与维护 | 追加新一期并更新小计 | 处理补录、撤销与重复流水 | 合并迟到更正和版本替代，保护封账期并避免重复入账 |
| 业务决策与放行 | 按明确阈值逐笔判断 | 联合额度、有效期与缺失证据决定动作 | 多笔共享额度，按优先级、否决规则和例外授权分配 |

**分档看依赖和例外。** 简单题有清楚的局部目标。中等题要串起两个以上步骤，通常有跨表关联或例外。困难题里，前一步的选择会影响后续状态，还要同时满足冲突处理、历史保护或资源约束。单纯加行数不升档。用[分档量表](docs/protocol.md)处理争议，在看模型输出前定档。

## 2. 把一道题交给 Agent

公开输入采用 UTF-8 JSONL，每行一个对象。以下是**接口演示**，可用来核对字段和运行流程。正式题库另建，切勿混入演示行。

```json
{"id":"demo-fill-01","capability":"模板补全","difficulty":"easy","prompt":"读取报价表。第 1 行为表头，A 至 D 列依次为编号、数量、单价、金额，单位为元。只补 D2 和 D3，金额等于数量乘单价，输出数值。提交 JSON 对象，edits 是数组，每项含 sheet、cell、value。每格只出现一次，顺序不限，不得改动其余单元格。","resources":{"报价表":[["编号","数量","单价","金额"],["X",3,12,null],["Y",2,17,null]]},"deliverable":{"type":"json","name":"edits.json","required_keys":["edits"]}}
```

| 公开字段 | 组员要写清的内容 |
| --- | --- |
| `id` | 全组唯一、长期稳定，建议加组员或主题前缀 |
| `capability`、`difficulty` | 上表的中文主能力全名和英文难度。仅用于调度和统计，Agent 不会收到这两个标签字段 |
| `prompt` | 目标、范围、口径、边界、冲突优先级、交付格式。规则要公开，参考结果单独存放 |
| `resources` | 至少一份具名资料，可嵌入 JSON 或通过 `{"xlsx":"books/报价.xlsx"}` 引用附件。二维表建议首行为列名，空白用 `null`，给出主键与单位 |
| `deliverable` | 每题一个文件，支持 JSON、CSV、文本、新建简化 XLSX 或编辑模板副本。公开结构要求会自动附加到题面 |

**根据操作选择输入。** 对于纯数值和规则推理，用 `read` 读取 JSON、`calc` 试算、`append` 分段暂存、`submit` 交付。若表格布局、现有公式或可写范围影响正确性，用 [XLSX 附件](docs/xlsx.md)。Agent 通过 `list_sheets`、`read_range`、`recalculate` 操作，模板题还可 `write_range` 后提交。工具只访问本题已冻结的资料。桌面 Excel、外部链接和任意脚本均不可用。

## 3. 安装和离线检查

在 Linux、macOS 或 WSL 中使用 Git 克隆仓库。建议使用 Node.js 22.22.0、npm 10.9.4 和 Python 3.12.3。Node.js 至少为 22.19.0，计算工具需要 Python 3.10 或更高版本。首次安装依赖需要联网。以下命令均不调用百炼。

```bash
git clone https://github.com/Northern-byte-bit/Pi-DS-Table.git
cd Pi-DS-Table
python3 -m venv .venv
source .venv/bin/activate
npm ci --ignore-scripts --no-audit --no-fund
python3 -m pip install -r requirements-xlsx.txt
mkdir -p data
```

只准备题目时，用 Python 就能运行 `plan`。如果题目既不读取也不生成 XLSX，可省略安装 `requirements-xlsx.txt` 的步骤。暂时没有自己的题库时，可以把第 2 节的单行 JSON 保存为 `data/tasks.jsonl`，完成下面的离线检查，演示题不要用于正式运行。

**从 2.2 升级时，请克隆到新目录。** 保留旧目录便于复现。新包中的 `bench.py` 是 2.2 原始执行器，供已有验证脚本使用。它无法解析 Excel 附件。新任务请统一走 `harness.py`。纯 JSONL 使用原协议，含 Excel 附件的批次使用独立的 `pi-ds-table-2.3-xlsx` 协议。计划和运行目录不要跨版本拼接。

正式评测时，将自己的公开题目保存为 `data/tasks.jsonl`。一份计划对应一次冻结的题库与运行设置。

```bash
python3 harness.py plan --team --input data/tasks.jsonl --out plan.json
python3 harness.py check --plan plan.json
python3 harness.py simulate --plan plan.json --fail-first 1 --trace --out outputs
```

- `plan` 检查团队字段和配置。查看 `capability_matrix` 的五行三列及预计最大请求数。0 表示没有该类题，不要求每位组员填满 15 格。已有计划受保护，修改题目后请换新文件名。
- `check` 检查 Pi 依赖、输入结构、初始上下文和单份资料大小。`simulate` 用预设回复走工具、重试、落盘和汇总流程。模拟结果只用于检查环境。
- 相同协议的组员之间对齐 `protocol_id`，核对运行版本和评分规则。只有题目及其分档等也相同时，才应要求 `plan_id` 一致。对不同题集报告各自的题量和分档，避免直接用总分比较难度。

## 4. 运行真实评测

**只有 `run` 会请求百炼并可能产生费用。** 先核对本人的工作空间、模型授权和费用限制。只允许使用免费额度时，先在控制台为该模型开启“免费额度用完即停”。本程序不会替你设置云端开关或判断优惠券抵扣。

```bash
python3 harness.py run --plan plan.json --trace --out outputs
```

交互式终端会提示输入北京工作空间的 Base URL 和本人的 API Key，密钥输入不回显。地址格式为 `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，请将 `{WorkspaceId}` 换成本人工作空间 ID。也可由受控环境注入 `BAILIAN_BASE_URL` 和 `DASHSCOPE_API_KEY`。不要把密钥放进题目、README、聊天或压缩包。`--trace` 会保存题面和工具内容，分享记录前先脱敏。

**团队默认配置**采用 Pi Agent Core 1.10.0 和 `deepseek-v4.1-flash-1017`，关闭深度思考，温度 0.2，串行调用工具。各项均为单次尝试上限。

| 难度 | 模型回复 / 工具调用 | 单轮 / 累计输出 tokens | 单次上下文 / 累计输入 | 时限 |
| --- | ---: | ---: | ---: | ---: |
| easy | 3 / 4 | 512 / 1,024 | 8 / 24 KiB | 120 秒 |
| medium | 4 / 6 | 640 / 1,536 | 16 / 48 KiB | 180 秒 |
| hard | 6 / 10 | 1,024 / 3,072 | 32 / 128 KiB | 300 秒 |

每题最多 **3 次独立尝试，含首次**。首份通过公开结构检查的产物立即锁定。未提交、格式错误或本次预算耗尽，才有机会从干净会话再试。评分器事后运行，答错不会触发重做。明确内容拦截和结构化拒答结束本题，额度、鉴权及未恢复的服务故障停止整批。[故障分类](docs/blocks.md)

需要调整时，统一修改 [config/protocol.json](config/protocol.json)，或在 `plan` 命令中加 `--max-attempts 2`。全组重新生成计划并核对摘要。批次默认最多 600 次 HTTP 请求，已报告用量达 650,000 tokens 后停止新尝试，最后一次可能超出。两者都不能保证零扣费。

## 5. 看交付、算成绩、定位失败

运行时会打印独立目录 `outputs/live-…`。先查 `summary.json` 的 `complete` 和 `stop_reason`。`predictions.jsonl` 为逐题结果，用 `attempt_dir` 找各次尝试的 `trace.json`、`outcome.json`，用 `artifact.path` 找交付物。路径都相对于该次运行目录。

**交付率衡量产物是否有效，业务得分衡量答案是否正确。** 例如上方演示只检查 JSON 中有 `edits` 键，错金额、重复修改和越界修改需要组员的评分器判定。评分器独立读取该次运行和私有答案，为每个有效交付写一行 `scores.jsonl`，只含 `plan_id`、`model`、`id`、`score`。使用实际标识，分数在 0 到 1 之间。

```bash
# 把路径换成程序打印的真实运行目录
RUN="outputs/live-实际目录名"
python3 harness.py report --run "$RUN" --scores scores.jsonl --out graded.json
```

| 在 `graded.json` 的 `models[模型 ID]` 下查找 | 如何解读 |
| --- | --- |
| `overall.first_attempt_delivery_rate`、`overall.final_delivery_rate` | 首试和最终交付率。逐题 `failed_attempts` 记录有效交付前的失败次数，未交付时记录已发生的普通失败次数 |
| `first_attempt_score`、`micro_score`、`macro_score` | 首试平均分、全题平均分、已覆盖难度的等权平均分。只有全部题采用 0/1 评分时，平均分才可称为正确率 |
| `by_capability → 模板补全 → by_difficulty → hard` | 该组合的题量、交付、拦截、资源和得分。仅展示存在的分组。样本少时连同分母一起报告 |

遇到中断缺题，完整得分留空。明确被拦、拒答或耗尽尝试仍未交付的题，在完整批次的端到端评分中计零，并分别记录原因。最后保留公开题、私有评分器版本、计划、轨迹、交付物及分数。**分享环境时直接发送 GitHub 链接。不要把个人数据和评测结果提交到公开仓库。**

## 6. 开发者离线自检

在第 3 节安装完成后，从仓库根目录执行。测试使用合成夹具和模拟响应，无须百炼凭据。若没有安装 Node 依赖，Python 的完整 Pi 集成测试会跳过。

```bash
python3 -B -m unittest discover -s tests -p 'test_*.py'
PIDS_PYTHON="$(command -v python3)" node --test tests/*.mjs
```

本版的 XLSX 工具只覆盖区域级操作和常用公式子集，参见[工作簿约定](docs/xlsx.md)。部分使用默认内容类型声明的工作簿会在冻结时被拒绝，遇到 `invalid_workbook_content_type` 请记录为输入兼容性问题。不要用含真实业务信息的工作簿提交公开问题。
