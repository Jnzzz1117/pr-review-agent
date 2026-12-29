# PR 医生 · AI 代码评审 Agent

PR 医生是一款面向 GitHub 上 Python 仓库的代码评审助手，计划在开发者提交 PR 后结合静态检查与大模型分析，把可定位的问题和建议直接发到变更行，并在 PR 中汇总评审结果。

**当前状态**　阶段 1 已实现，待验收。可以在本地回放 Python PR 样本，获得结构化评审结果。暂不接收 GitHub 事件、不发布评论、不访问模型服务。

## 定位与边界

本地 CLI 从 fixture 中读取变更后的 Python 文件，运行 ruff 和 bandit，按 diff 定位发现，并可离线验证模拟模型的意见。模型不可用时保留静态结果，在 JSON 中标记降级。数据库记录评审耗时、调用尝试和可用的用量信息，预留反馈表。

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
| 1 | 用 fixture 和 mock 跑通本地 CLI 评审闭环 | 已实现，待验收 |
| 2 | 接入真实 GitHub App，在 PR 上发布评审 | 未开始 |
| 3 | 完成基准评测、CI、容器部署与演示 | 未开始 |
| 4 | 在隔离沙箱中复现指定问题 | 可选，须另行批准 |

每个阶段都需独立验收。详见[路线图](docs/roadmap.md)、[初始设计取舍](docs/design-decisions.md)和[全局约束](AGENTS.md)。

## 本地启动与验收

以下命令在 Windows PowerShell 7 的项目根目录运行。需要 Python 3.13 和运行中的本机 MySQL 8。阶段 1 无需 Redis、GitHub App、模型服务或 Docker。

### 1. 首次准备环境

```powershell
D:\Python313\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip check
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

在本机编辑根目录 `.env`，将 `DATABASE_URL` 中的密码占位符替换成经过 URL 编码的本机密码（如 `#` 写为 `%23`）。主机固定为 `127.0.0.1:3306`，库名固定为 `pr_review`，字符集使用 `utf8mb4`。保留 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 为空。进程环境变量优先于文件。配置文件和虚拟环境均不提交。

### 2. 建库与迁移

仅首次建库时在 MySQL 客户端执行以下语句。若已有同名库，先核实归属，切勿删除或覆盖。已完成本项目初始化的环境可直接检查迁移版本。

```sql
CREATE DATABASE pr_review CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
```

```powershell
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\alembic.exe current
.venv\Scripts\alembic.exe check
```

版本为 `0001_local_review (head)`。在 MySQL 执行 `SHOW TABLES FROM pr_review;`，应看到 `review_run`、`finding`、`feedback`、`llm_call_log` 四张业务表，以及 Alembic 的版本表 `alembic_version`。

### 3. 回放和验证

```powershell
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_001.json
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_001.json
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_002.json
```

pytest 只用内存 SQLite，拒绝 MySQL 与外部连接。CLI 和 Alembic 只接受本机 MySQL 的独立库。CLI 成功时退出码为 0，stdout 只含一个 JSON 文档，可直接管道到 `ConvertFrom-Json`。结构化日志与错误走 stderr，失败返回非零退出码。

| 样本 | 默认输出 | 重放行为 |
| --- | --- | --- |
| [pr_001.json](tests/fixtures/pr_001.json) | 第 5 行 bandit B307（major），第 1 行 ruff F401（minor），均为静态、可定位 | 相同 run_id、findings 与首次耗时，库中该版本仍只有 1 条评审、2 条发现 |
| [pr_002.json](tests/fixtures/pr_002.json) | 无发现 | 相同版本复用空结果 |

默认两份样本都返回 `degraded=true` 和 `stats.llm_called=false`，调用日志表不会新增记录。下例取自干净样本的本地输出，编号和耗时随环境而变。

```json
{
  "findings": [],
  "degraded": true,
  "stats": {
    "run_id": 2,
    "repo_full_name": "example/py-utils",
    "pr_number": 2,
    "head_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "finding_count": 0,
    "by_severity": {"blocker": 0, "major": 0, "minor": 0},
    "static_count": 0,
    "llm_count": 0,
    "truncated_count": 0,
    "duration_ms": 340,
    "llm_called": false
  }
}
```

可在每次执行后用以下只读查询核对幂等性。

```sql
SELECT r.id, r.repo_full_name, r.pr_number, r.head_sha, r.degraded, COUNT(f.id) AS findings
FROM pr_review.review_run AS r
LEFT JOIN pr_review.finding AS f ON f.review_run_id = r.id
GROUP BY r.id, r.repo_full_name, r.pr_number, r.head_sha, r.degraded
ORDER BY r.id;
SELECT COUNT(*) AS model_calls FROM pr_review.llm_call_log;
```

### 4. 编写自己的 fixture

使用 UTF-8 JSON。仓库全名、正整数 PR 编号和十六进制 head SHA（7 至 64 位）共同标识一个版本。每个文件必须提供相对路径、状态、统一 diff 和变更后的完整文本。可在顶层额外提供 `readme`、`commit_message`。同一路径只能出现一次。

```json
{
  "repo_full_name": "example/py-utils",
  "pr_number": 3,
  "head_sha": "fc1ee56d04ea21af0de6a4f538048b3ba58fe534",
  "title": "去掉首尾空白",
  "files": [{
    "filename": "src/names.py",
    "status": "modified",
    "patch": "@@ -1,2 +1,2 @@\n def clean(name):\n-    return name\n+    return name.strip()\n",
    "content": "def clean(name):\n    return name.strip()\n"
  }]
}
```

`status` 支持 `added`、`modified`、`renamed`、`removed` 或 `deleted`。只扫描未删除的 `.py` 文件。变更行与上下文必须匹配 `content`，新增行以新文件侧行号为准。每条发现包含位置、级别、类别、标题、说明、建议、置信度、来源和 `in_diff`。只有 `in_diff=true` 才是行内候选，超出上限的数量见 `truncated_count`。

**回放同一版本不会重新扫描或调用模型。** 修改样本、配置或模拟响应后，若要生成新评审，请在独立样本中使用新版本标识，保留原有评审记录。

### 5. 可选的离线模型路径

默认只做静态评审。用 `.venv\Scripts\python.exe -m pytest -q tests/unit/test_review.py` 可验证模拟成功、超时、校验失败与降级，无需修改配置。

如需在 CLI 回放自备的模型响应，使用未评审过的样本，在本机 `.env` 为三个 LLM 配置项填写非空的离线占位值，再向 review 命令追加 `--mock-response 路径`。该 UTF-8 文件应包含 JSON 数组，空结果可用 `[]`。每个对象必须提供 `file_path`、`line`、`severity`、`category`、`title`、`body`、`suggestion`、`confidence`。来源和行号有效性由程序决定。响应经 httpx MockTransport 在进程内回放，不接收或发送真实模型请求。不需要真实密钥。

| 配置 | 默认值 | 作用 |
| --- | --- | --- |
| `MAX_COMMENTS_PER_PR` | 5 | 去重后的行内候选上限 |
| `SCAN_TIMEOUT_SECONDS` | 30 | 每个文件每个静态工具的超时秒数 |
| `LLM_TIMEOUT_SECONDS` | 60 | 模型单次调用超时秒数 |
| `LLM_MAX_RETRIES` | 1 | 允许 0 或 1 次重试 |
| `LLM_MAX_COST_PER_PR` | 0.10 | 每次评审的模型预算（美元），0 禁用；离线回放无费用 |

## 目录结构

| 路径 | 职责 |
| --- | --- |
| `app/cli.py`、`app/core/` | 入口、日志与配置 |
| `app/schemas/`、`app/services/` | 数据校验、diff 解析、扫描、提示词与评审编排 |
| `app/integrations/` | 可替换的模型接口与离线客户端 |
| `app/db/` | 同步数据库连接、ORM 模型与 Alembic 迁移 |
| `tests/fixtures/`、`tests/unit/` | 可回放的样本与隔离测试 |
| `docs/` | 路线图与取舍记录 |

## GitHub 协作规则

- 仅阶段 0 初始提交可直接写入 `main`。后续从最新 `main` 创建 `feat/phase-1-local-loop`、`feat/phase-2-github-app` 或 `feat/phase-3-eval-hardening`，修复使用 `fix/<范围>`。
- 按 Conventional Commits 小步提交。阶段完成后推送分支并向 `main` 提 PR，附变更摘要、关键改动、实测命令与输出、手动验收步骤、风险和逐项验收清单。
- 阶段 3 启用 CI，执行 `ruff check` 和 `pytest -q`。CI 未通过不得请求合并。未经确认不得合并或进入下一阶段，禁止强推或重写已推送的主分支历史。
- 阶段 1–3 验收合并后依次在 `main` 打带注释的版本标签 `v0.1.0`、`v0.2.0`、`v0.3.0`。
