# A 系统 V1 模型 Rubric 运行说明

该门禁使用系统实际的 OpenAI-compatible `ModelClient` 和 Worker 自动核心解释流程，不调用第二个模型评分。固定 fixture、模型名称、Provider 地址摘要、temperature=0、超时、任务上限、输入 token 预算、最多两次重试和 rubric 连续运行三次；每轮聚合 `business.refund` 数据对象与退款流程的结构化解释。

## 配置与运行

API key 必须放在仅包含密钥的绝对路径文件中。报告目录可选；默认写入 `artifacts/model-rubric`。

```bash
export A_SYSTEM_MODEL_BASE_URL='https://provider.example/v1'
export A_SYSTEM_MODEL_NAME='fixed-model-version'
export A_SYSTEM_MODEL_API_KEY_FILE='/run/secrets/model_api_key'
export A_SYSTEM_MODEL_RUBRIC_REPORT_DIR='/tmp/a-system-model-rubric'
./scripts/verify.sh model
```

缺少任一配置时命令返回状态码 3，表示未执行，不是通过。Provider 失败、任一轮 rubric 不通过或结构化引用越界时返回 1。

## 自动判定

机器规则位于 `fixtures/expected/model-rubric.yaml`，覆盖：

- `must_include` 全部命中；
- `must_not_claim` 违规为 0；
- `useful_detail` 命中率至少 80%；
- 所有 supported claim 有引用，且引用属于对应目标的证据白名单；
- 固定导航对象全部存在；
- 三轮均有成功的真实 `ModelRun`，且每轮规则全部通过。

报告不保存 API key、Provider 完整地址、提示词、证据正文或模型原文。它保存上述非敏感冻结配置及其 SHA-256、rubric/结构化结果 SHA-256、规则布尔值、引用和 claim 计数、token 用量及失败类型。完整模型结果只存在于该次临时 A 系统实例中，场景结束后删除。

## 上线后持续反馈

正式模型门禁在三轮自动判定全部通过时完成，不增加一次性人工核签。模型 insight 始终携带证据并展示 `unknown/possible/unsupported`，不承诺覆盖所有业务语义或永久保持 100% 正确。

实际用户上线后持续反馈完成状态误解、动态 SQL 条件偏差、表达不清或无用内容。每条问题记录系统版本、输入版本、目标、结论、证据和影响范围；团队整改后在后续版本重跑本门禁及相关 fixture。报告采用严格字段契约，旧的 `manual_review` 字段会作为未知字段被拒绝。

CI secrets 名为 `MODEL_RUBRIC_BASE_URL`、`MODEL_RUBRIC_MODEL` 和 `MODEL_RUBRIC_API_KEY`。三项都存在时 CI 执行门禁并上传脱敏报告；任一项缺失时返回 3，属于未执行的开放发布门禁，不产生绿色结论。
