# 百炼拦截处理 · 团队版 2.3

确认平台内容拦截或结构化拒答后，当前题结束，继续下一题。程序不会改写题目、切换模型、反复提交被拦内容或更改云端计费设置。

## 如何定位

1. 查看运行目录下的 `policy_events.jsonl`。首次出现平台拦截或结构化拒答时才会创建这个文件。每行给出题号、模型、主能力、难度、尝试序号、此前未交付次数，以及可用的 HTTP 状态、错误码、请求 ID、拦截阶段和用量缺失标记。
2. 根据 `predictions.jsonl` 的 `attempt_dir` 查看逐次 `outcome.json` 和 `trace.json`。日志不保存被拦响应正文，开 `--trace` 时仍会保留先前发出的请求、题面及工具返回。分享排查材料时只分享必要且已脱敏的字段。
3. 只有明确说明输入或输出时，阶段才记为 `input` 或 `output`。笼统的 Input or output 返回 `unknown`。后续轮的输入可能包含先前的对话和工具返回，不能据此认定题面本身有问题。
4. 若怀疑合规内容被误判，可保留 request ID、模型名和时间，按[阿里云百炼错误码说明](https://help.aliyun.com/zh/model-studio/error-code)提交工单。题面需要修订时，重新生成计划，在组内统一修订版本并保留复测记录。原始记录保留。

## 处理规则

| 观察到的返回 | 记录与后续动作 |
| --- | --- |
| `DataInspectionFailed`、`data_inspection_failed` 等明确审核错误码 | `policy_blocked`。当前题停止，不消耗剩下的尝试名额 |
| 兼容响应中的 `finish_reason=content_filter` | 同上。拒绝使用残缺输出，不执行其中的工具调用 |
| 兼容响应中的结构化 `message.refusal` 或 `finish_reason=refusal` | `model_refusal`。单独统计，当前题停止 |
| 正常正文包含“抱歉”等字样 | 不凭关键词推断拦截。走原有工具、产物验收及外部评分。文本模式下仍需评分器判断正文是否真正作答 |
| 模型没有提交、文件缺列或无法通过结构检查 | 沿用配置里的尝试上限，直到首份有效产物或耗尽 |
| 明确速率限制的 429，如 `Throttling.RateQuota`、`throttling.data_inspection` | 默认等 2 秒，每次独立尝试最多原样重传 1 次，受 HTTP 总量和时间限制。仍失败则停批 |
| `AllocationQuota.FreeTierOnly`、不可确认原因的 429、普通 401/403、未知 400、5xx 或网络故障 | 保守停批。核查剩余额度、密钥、工作空间、模型授权和接口状态。不要通过重试来排查可能付费的请求 |

兼容字段用于识别常见接口返回，百炼各模型未必都会提供。审核服务限流和审核服务故障与内容审核命中是不同事件。错误码分类见 `src/response.mjs`。未返回用量时以 `usage_unknown` 标记，批次 `reported_tokens` 只汇总实际返回的用量，不能据此认定未扣费。

## 失败计数与评分

- 首次调用即被拦时，`attempts_used=1`、`failed_attempts=0`、`first_valid_attempt=null`。如果第一次产物无效，第二次被拦，则分别为 2、1、null，无第三次调用。平台拦截和结构化拒答另计。请求数及已知消耗照常累计。
- 端到端交付率按原题集统计。导入外部分数时，拦截或明确拒答导致的无交付按 0 分计。无需额外提供这类题的评分。
- `common_unblocked.n` 给出无拦截、无明确拒答且运行记录完整的题数。`models[模型].common_unblocked_score` 只在导入评分后提供。普通无效交付仍按 0 分计。该子集为空时返回 null。这个子集可能存在选择偏差，只用于诊断。
- `models[模型].overall` 、`by_difficulty` 和 `by_capability` 按组提供 `policy_blocked`、`model_refusal`、`policy_block_rate`、`model_refusal_rate`、`block_stage_counts`。因额度或基础设施故障缺题时，完整得分留空。

## 恢复评测

先查看本次运行目录的 `summary.json` 和 `predictions.jsonl`，记录受影响的题号与原因。修订题面或配置后，用新文件名重新生成计划。可按 [README 第 3 节](../README.md) 执行 `check` 和 `simulate`，确认流程正常。模拟不会向百炼发送请求，也无法判定真实平台是否拦截。保留原记录，将复测单独存放。
