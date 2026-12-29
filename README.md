# PR 医生 · AI 代码评审 Agent

PR 医生是一款面向 GitHub 上 Python 仓库的代码评审助手，计划在开发者提交 PR 后结合静态检查与大模型分析，把可定位的问题和建议直接发到变更行，并在 PR 中汇总评审结果。

**当前状态**　阶段 0 已完成。仓库已包含全局约束、配置示例和设计文档，尚无可运行应用。

## 定位与边界

评审从 diff、相关上下文和仓库规范出发，先运行 ruff 与 bandit，再校验模型返回的结构化意见。模型不可用时保留静态结果，并在汇总中标明降级。每次评审记录耗时、token、估算成本与反馈。

- 同一仓库、PR 和 head SHA 只发布一次。行内评论只针对新增或修改的行，其他发现进入汇总。同一位置的同类问题按严重级去重，默认每个 PR 最多保留 5 条有效评论。
- MVP 只支持 GitHub 和 Python。评审提供建议，不生成或修改代码，不自动修复或合并 PR。阶段 0–3 不检出、不执行 PR 代码。
- PR 内容均视为不可信数据。不开发管理后台、前端或多租户计费功能。

## 固定技术栈

| 范围 | 选型 |
| --- | --- |
| 本地环境 | Windows、PowerShell 7、Python 3.13、Node.js 22 |
| API 与配置 | FastAPI、Pydantic v2、httpx、loguru |
| 数据与迁移 | MySQL 8（独立库 `pr_review`）、SQLAlchemy 2.0 同步 session、PyMySQL、Alembic。SQLite 仅用于临时单元测试 |
| 队列 | Arq + Redis，本机由 Memurai 提供 Redis 服务 |
| 评审与测试 | ruff、bandit、pytest，GitHub 和 LLM 在测试中使用 mock |
| 外部接口 | GitHub App、OpenAI 兼容接口、自写 LLMClient，不引入 LangChain 或 LlamaIndex |
| 工程化 | 阶段 3 引入 Docker Compose 与 GitHub Actions |

## 阶段路线

| 阶段 | 交付目标 | 状态 |
| --- | --- | --- |
| 0 | 仓库初始化与全局约束 | 已完成 |
| 1 | 用 fixture 和 mock 跑通本地 CLI 评审闭环 | 未开始 |
| 2 | 接入真实 GitHub App，在 PR 上发布评审 | 未开始 |
| 3 | 完成基准评测、CI、容器部署与演示 | 未开始 |
| 4 | 在隔离沙箱中复现指定问题 | 可选，须另行批准 |

每个阶段都需独立验收。详见[路线图](docs/roadmap.md)、[初始设计取舍](docs/design-decisions.md)和[全局约束](AGENTS.md)。

## 目录结构

```text
pr-review-agent/
├── AGENTS.md
├── .gitignore
├── .env.example
├── README.md
└── docs/
    ├── roadmap.md
    └── design-decisions.md
```

后续阶段按需创建 `app/`（接口、服务、集成、数据与任务）和 `tests/`（单元测试、样本与评测）。

## 本地启动

阶段 0 无需启动服务。阶段 1 补充环境准备、独立数据库迁移和本地 CLI 验证步骤，阶段 2 补充 webhook 与 worker 启动方法。配置示例见 [`.env.example`](.env.example)。真实配置仅保存在本机根目录 `.env`，不得提交密钥或私钥。

## GitHub 协作规则

- 仅阶段 0 初始提交可直接写入 `main`。后续从最新 `main` 创建 `feat/phase-1-local-loop`、`feat/phase-2-github-app` 或 `feat/phase-3-eval-hardening`，修复使用 `fix/<范围>`。
- 按 Conventional Commits 小步提交。阶段完成后推送分支并向 `main` 提 PR，附变更摘要、关键改动、实测命令与输出、手动验收步骤、风险和逐项验收清单。
- 阶段 3 启用 CI，执行 `ruff check` 和 `pytest -q`。CI 未通过不得请求合并。未经确认不得合并或进入下一阶段，禁止强推或重写已推送的主分支历史。
- 阶段 1–3 验收合并后依次在 `main` 打带注释的版本标签 `v0.1.0`、`v0.2.0`、`v0.3.0`。
