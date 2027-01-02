# PR 医生路线图

各阶段分别验收。完成当前阶段后停下汇报，获得确认后再进入下一阶段。阶段 0 的初始化状态见 [README](../README.md)，全局约束见 [AGENTS.md](../AGENTS.md)。

## 阶段 1 · 本地闭环

**状态**　已通过 PR #1 合入 main。复现步骤见 [README](../README.md#本地启动与验收)。

**目标**　通过 CLI 回放本地 PR 样本，串联 diff 解析、过滤、上下文装配、ruff 与 bandit 扫描、模拟模型评审、结果校验和持久化。

**不做**　不接收真实 webhook，不访问真实 GitHub 或 LLM，不发布评论，不检出或执行 PR 代码。

**验收标准**

- 至少准备一个含缺陷样本和一个干净样本。运行 `python -m app.cli review --fixture tests/fixtures/pr_001.json`，输出含 `findings`、`degraded`、`stats` 的有效 JSON，结果与样本预期一致。
- 没有模型配置、调用超时或返回非法 JSON 时仅保留静态结果，标记降级。模拟模型正常返回时验证结构化结果。
- 用 Alembic 在独立的 `pr_review` 库建立 review_run、finding、feedback、llm_call_log 和必要唯一约束。重复回放同一版本不会重复生成有效评审或发现。
- `ruff check` 通过，`pytest -q` 至少 20 条测试全部通过，外部接口全部使用 mock。

## 阶段 2 · GitHub App 接入

**状态**　已完成。[PR #3](https://github.com/Jnzzz1117/pr-review-agent/pull/3) 合并提交 `5d1e060`，标签 `v0.2.0`。[真实 PR 联调记录](../README.md#真实-pr-联调记录)显示，关闭 LLM 时约 7 秒内发出行内与汇总评论，重复投递未新增评审、发现或评论。模型用量和费用仅通过模拟响应验证。

**目标**　将真实 Pull request 事件交给后台 worker 评审，向原 PR 发布行内与汇总评论。App 只申请 Contents 只读、Pull requests 读写和 Metadata 只读权限。

**不做**　不扩展到其他平台或语言，不自动修复、合并或执行 PR 代码，不将真实凭据引入自动化测试。

**验收标准**

- `POST /webhooks/github` 验签失败返回 403。合法的 pull_request 事件仅处理 opened、reopened、synchronize，接收入队返回 202，忽略其他事件返回 200。
- 对含可定位缺陷的真实 PR，在 60 秒内看到行内和汇总评论。行内评论只落在变更行，无法定位的发现进入汇总。汇总列明严重级统计、降级状态、耗时和截断情况。
- 重放 delivery、重复投递同一仓库与 PR 的相同 head_sha 或重试任务，都不重复发布。关闭 LLM 后仍发布纯静态结果并标记降级。
- 实际模型调用可追踪 token、耗时与估算成本。日志无凭据和完整提示词。`ruff check` 和 `pytest -q` 通过。

## 阶段 3 · 评测与工程化

**状态**　已完成。[PR #4](https://github.com/Jnzzz1117/pr-review-agent/pull/4) 合并提交 `c2165c6`，标签 `v0.3.0`。见[评测报告](eval.md)、[工作流](../.github/workflows/ci.yml)、[Compose 启动说明](../README.md#快速验证-compose-演示环境)和[演示脚本](../README.md#3-分钟演示脚本)。本轮模型使用人工离线回放，真实模型效果、用量与费用待授权后补测。

**目标**　量化混合评审相对单独使用静态检查或模型的效果，并提供可重复的验证、部署和演示流程。

**不做**　不引入管理后台、多租户计费或沙箱，不执行 PR 代码，不在 CI 调用真实 GitHub App 或模型。

**验收标准**

- benchmark 至少含 30 条注入缺陷。仓库脚本可复现纯静态、纯 LLM、混合三组的召回率、误报率、P95 延迟与单 PR 成本，报告写入 `docs/eval.md`。
- 回归测试覆盖去重、严重级排序、评论封顶与提示词注入。注释中的诱导指令不能改变规则或泄露信息。
- GitHub Actions 在 PR 和推送到 main 时运行 `ruff check` 与 `pytest -q`，全部通过且无需真实凭据。
- `docker compose up -d --build` 可启动服务，健康检查可访问。README 包含架构图、3 分钟演示脚本和真实 PR 评论截图或链接。

## 阶段 4 · 可选沙箱复现

**状态**　已实现，待验收。独立命令默认关闭，需显式指定受控用例和 `--enable`。见[用法](../README.md#可选沙箱复现)、[隔离验证](sandbox-verification.md)及[三态实验](sandbox-experiments.md)。

**目标**　仅在另行批准后，评估能否在隔离环境中复现指定发现，记录复现证据和局限。

**不做**　不在宿主机直接执行 PR 代码，不联网，不写入源仓库，不传入真实密钥，不将复现设为默认评审步骤。

**验收标准**

- 独立验证 Docker 隔离、只读挂载、无网络和超时终止。受控测试中，写入源文件与外联尝试均失败，超时任务被终止。
- 隔离条件不足时拒绝启动。复现失败或超时不影响基础评审，结果明确区分已复现、未复现和无法验证。
- `ruff check` 和 `pytest -q` 通过，单独提交隔离验证与复现实验记录，等待验收。
