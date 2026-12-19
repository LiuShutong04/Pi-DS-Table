# 工作簿输入与验收

[返回 README](../README.md) · [评分设计](authoring.md) · [预算表](protocol.md)

## 哪些题需要工作簿

先问一个问题。把工作簿整理成带标签的数值表以后，解决任务所必需的信息还在吗？

- **信息仍然完整**。例如依据费用规则设计能承受输入变化的公式，直接在 JSONL 里列出变量、数值和单位即可。保留公式交付与隐藏输入复算，便于判断是哪一步的业务规则失效。
- **必须查看工作簿才能取证**。例如需要查看多个工作表中的依赖关系，找到错引单元格并出具审计意见。提供只读 XLSX，交付 JSON、CSV 或文本。
- **必须修改工作簿**。例如要补回模板中的公式，还要保留原明细和合并表头。提供 XLSX 和可写范围，交付修改副本。

[FinQA](https://github.com/czyssrs/FinQA) 把财务文本、表格、推理程序和执行结果组织到结构化记录中。[SpreadsheetBench 2](https://github.com/RUCKBReasoning/SpreadsheetBench-2) 在 JSON 题单中引用工作簿，并指定目标位置。[SpreadsheetBench 初版](https://arxiv.org/abs/2406.14991) 为同一指令设置多份不同数值的表格，以检验方案是否稳健。本环境把题单与附件分开，评分器和标准答案始终私有。

## 批量题单

目录中准备 `data/tasks.jsonl` 与 `data/books/报价.xlsx`。假定工作簿含「订单」和「汇总」两张表，订单第 2、3 行 B、C 列为数量和单价，汇总 B2 为待填金额。下列每行都是一题，可只用其中一行。正式题库不含演示数据。

```jsonl
{"id":"quotation-read","capability":"业务决策与放行","difficulty":"easy","prompt":"计算订单表第 2、3 行的含税金额总和。B 列为数量，C 列为含税单价，单位元。总和不超过 2000 元才放行。交付 total 数值和 allow 布尔值。","resources":{"报价":{"xlsx":"books/报价.xlsx"}},"deliverable":{"type":"json","name":"review.json","required_keys":["total","allow"]}}
{"id":"quotation-edit","capability":"模板补全","difficulty":"easy","prompt":"订单表第 2、3 行 B 列为数量，C 列为含税单价，单位元。请在汇总表 B2 填入两笔订单的含税总金额公式，数量或单价变更后应自动联动。其余内容保持不变。","resources":{"报价":{"xlsx":"books/报价.xlsx","write_ranges":{"汇总":["B2"]}}},"deliverable":{"type":"xlsx","name":"filled.xlsx","sheets":["订单","汇总"],"required_cells":{"汇总":["B2"]}}}
```

```bash
python3 harness.py plan --team --input data/tasks.jsonl --out excel-plan.json
python3 harness.py check --plan excel-plan.json
python3 harness.py simulate --plan excel-plan.json --fail-first 1 --trace --out outputs
```

上述步骤不调用模型。冻结时终端会提示识别到的工作簿题数，核对 `summary.workbooks`。模拟用占位数据检查通路，不代表题目做对或预算足够。实际测评按 [README 第 4 节](../README.md#4-运行真实评测)运行，并指定自己的计划文件。

- 题单与工作簿可一起压缩成 ZIP，题单放在根目录或唯一的一级目录内。路径相对题单，使用正斜杠。拒绝绝对路径、上级路径和符号链接。每题一本，可配其他 JSON 资料。所有工作表均视为公开。
- 省略 `write_ranges` 时只读。填写后必须交付 XLSX。按表声明允许编辑的单元格或矩形，例如 `{"汇总":["B2","D2:E9"]}`。保护区域仍可读取。合并区域只允许写左上角。
- `required_cells` 指定单格，`required_ranges` 指定矩形内逐格非空。可写范围和必填范围分别定义。审计题给出整个合理的可修改区域，避免权限清单直接暴露错误位置。若允许原样交付或无须修复，请改用只读题和审计记录。模板模式要求至少一条编辑。
- `plan.json` 内嵌整个附件并校验 SHA-256。执行时不依赖原路径。计划、模板副本、日志都可能含敏感数据，公开前检查文档属性、题面、公式和未使用的单元格。只用获授权且已脱敏的附件。任何私有答案不得藏在工作簿里。

## 单个工作簿

也可直接指定 `--input data/books/报价.xlsx`。在同一目录放 `报价.json`，写一个对象，省略 `resources`。系统自动把同名工作簿命名为 `workbook`。如需写入，把 `write_ranges` 放在顶层。一个文件本身无法说明要做什么、难度及交付条件，因此缺少配套说明时会停止。

```json
{"id":"quotation-only","capability":"模板补全","difficulty":"easy","prompt":"订单表第 2、3 行 B 列是数量，C 列是含税单价。请在汇总表 B2 填入引用订单明细的总金额公式，单位元。","write_ranges":{"汇总":["B2"]},"deliverable":{"type":"xlsx","name":"filled.xlsx","required_cells":{"汇总":["B2"]}}}
```

## Agent 能做什么

| 工具 | 输入和效果 |
| --- | --- |
| `list_sheets` | 列出工作表、已用范围和可写区域。初始题面已含表名和权限 |
| `read_range` | `{"sheet":"订单","range":"B2:C3"}`，读取当前内容、数字格式和相交的合并区域。公式单元格返回原式 |
| `write_range` | 模板模式可暂存一个区域。参数含 `sheet`、`range` 和等大的二维数组 `values`。公式以等号开头，`null` 清空 |
| `recalculate` | 参数与读取相同。用当前编辑状态试算指定区域，返回数值或错误 |
| `submit` | 模板题传 `{"edits":[{"sheet":"汇总","range":"B2","values":[["=订单!B2*订单!C2+订单!B3*订单!C3"]]}]}`。也可在暂存后传 `{}`。只读题沿用 `submit.answer` |

原始附件不会整本发给模型。每次试算和写入都计工具调用。静态 JSON 的 `read` 结果固定保留，工作簿旧观察按完整交互组压缩，最近一组保留。暂存状态独立于消息历史。重试从原始输入开始。**所有模型在同一道题上使用相同的工具、初始提示、三档预算及重试上限**。只读和可编辑任务的权限不同。

### 已支持的范围

- 支持简单的非加密 `.xlsx`。每题附件最多 4 MiB，至多 64 张表、10 万个单元格，批次附件合计最多 64 MiB。单块读取、写入或试算至多 512 格。单次尝试累计至多 128 块、4096 格编辑。超出上下文时需缩小取数范围。
- 受限试算支持 A1、绝对引用、跨表引用、算术、百分号、比较和函数 `SUM COUNT MIN MAX AVERAGE ROUND ABS IF AND OR NOT TRUE FALSE`。函数参数用英文逗号。单个聚合范围最多 1 万格。日期读取为 ISO 文本，试算按工作簿日期系统转成序列值。这里使用轻量试算器，不能保证与所有版本的 Excel 完全一致。
- 原始和新增公式都受支持范围限制。宏、外链、隐藏行列或工作表、命名区域、数据验证、条件格式、图表、批注、保护、复杂扩展及超出语法的函数可能导致拒绝。出题前先用真实附件做 `plan` 和 `check`。Excel 程序本身不参与运行。
- 写出副本时检查工作表、合并区域、值、公式和数字格式，标记打开后重算。没有预填公式缓存。不要用 `data_only=True` 读空缓存判错。动态判分应统一重算引擎和版本，对参考解和交付物使用同一设置。[SpreadsheetBench 2 Verified](https://spreadsheetbench.github.io/blog/spreadsheetbench-2-verified/) 记录过缓存和重算不一致导致的误判。

## 哪些变动要复测

**旧题原样复现。** 纯 JSON 计划沿用 2.2 协议。先核对旧计划的 `plan_id` 和 `protocol_id`。仅换目录、重新打包或增加未启用的工具，不会改变既有实验。

**改变模型能看到或调用的内容。** 换成实际工作簿、改变提示、预算、权限、模型或交付格式后，冻结新计划，对受影响题重新跑基线。只修改离线评分逻辑且旧交付物和轨迹足够时，可重评分并保留前后记录。若全组要以同一混合计划报告正式成绩，请与原有选题试测分开记录。

**结构验收与正确性分开。** 例如模板题可用数量 3、2，单价 12、17，核对合计 70。再把第一笔数量改为 4，应得到 82。只填 70 的副本虽然非空，仍须在私有评分中失败。正确的等价公式应通过。重算器或模板出错时先排查环境，不能把这类问题直接算作 Agent 缺陷。

## 大型模板试验分支 feature/xlsx-batch-tools

按 README 安装依赖后，可在仓库根目录运行以下离线检查。将 data/tasks.jsonl 换成自己的公开题单路径，附件路径相对于题单解析。工具与提示已变更，请重新生成计划。

```bash
python3 -B -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.mjs
python3 harness.py plan --input data/tasks.jsonl --config config/xlsx-pilot.json --out pilot-plan.json
python3 harness.py check --plan pilot-plan.json
```

试验配置需显式选择，团队默认配置保持原样。简单、中等、困难每次尝试分别允许 24、32、42 次工具调用，16、22、28 轮，480、720、960 秒。各档上下文 55000 字节，最多尝试三次。批次保护线为 600 次 HTTP 请求和已报告的 650000 tokens，触发后可能提前结束。十题按 3/4/3 分布全部耗尽预算时最多需要 690 次 HTTP 请求。正式实验前由团队统一预算。

| 新工具 | 示例参数 | 作用 |
| --- | --- | --- |
| `inspect_workbook` | `{}` | 逐表查看尺寸、公式数和可写区 |
| `read_ranges` | `{"ranges":[{"sheet":"订单","range":"B2:C3"},{"sheet":"汇总","range":"B2"}]}` | 顺序读取 1 至 16 块，每块最多 512 格 |
| `recalculate_ranges` | 同上 | 在同一编辑状态下试算各区域 |
| `fill_formula` | `{"sheet":"汇总","range":"B2:B101","formula":"=订单!B2*订单!C2"}` | 以目标左上角为起点，按相对、绝对和混合引用向右、向下填充 |
| `copy_range` | `{"source":{"sheet":"汇总","range":"B2:B5"},"sheet":"汇总","range":"B6:B9"}` | 等大复制普通值和公式，平移相对引用，保留目标格式。空格会清空目标，不支持日期对象或错误值 |
| `check_errors` | `{}` | 扫描全部可写位置，返回空格和试算错误总数及前十例。允许留空的位置也会报告。业务正确性须另行判分 |

后三项只在可编辑任务中提供。填充和复制单次最多 2048 格，内部拆为最多 512 格的编辑块，累计仍限 128 块和 4096 格，重复写入重复计数。越权时整次操作撤销。超出响应大小或上下文限制时请缩小范围。暂存完成后调用 `submit({})`。

试算额外支持 ROUNDUP、ROUNDDOWN、IFERROR、INDEX、MATCH、VLOOKUP、SUMIF、SUMIFS、COUNTIF、COUNTIFS。MATCH 末参数须为 0，VLOOKUP 末参数须为 FALSE 或 0。条件区域与求和区域须等大，不支持通配符。IFERROR 只处理部分计算错误，循环引用、资源上限和不支持的语法仍会报错。
