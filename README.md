# PR 医生 · AI 代码评审 Agent

PR 医生是一款面向 GitHub 上 Python 仓库的代码评审助手，在开发者提交 PR 后结合静态检查与大模型分析，把可定位的问题和建议直接发到变更行，并在 PR 中汇总评审结果。

**当前状态**　阶段 4 已实现，待验收。阶段 3 已完成，合并提交 [c2165c6](https://github.com/Jnzzz1117/pr-review-agent/commit/c2165c6d5586642e7d663b03b1ddf6c86ceb810d)，标签 `v0.3.0`。阶段 2 已完成，合并提交 [5d1e060](https://github.com/Jnzzz1117/pr-review-agent/commit/5d1e060e07ddb344548d13ef8808390ff93c3d89)，标签 `v0.2.0`。可查看[评测报告](docs/eval.md)、[演示脚本](#3-分钟演示脚本)和[真实 PR 联调记录](#真实-pr-联调记录)。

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
| 1 | 用 fixture 和 mock 跑通本地 CLI 评审闭环 | 已合并 |
| 2 | 接入真实 GitHub App，在 PR 上发布评审 | 已完成，`v0.2.0` |
| 3 | 完成基准评测、CI、容器部署与演示 | 已完成，`v0.3.0` |
| 4 | [可选沙箱复现](#可选沙箱复现) | 已实现，待验收 |

每个阶段都需独立验收。详见[路线图](docs/roadmap.md)、[初始设计取舍](docs/design-decisions.md)和[全局约束](AGENTS.md)。

## 评审架构

```mermaid
flowchart TD
    GH["GitHub App · Pull request"] -->|原始请求与签名| API["FastAPI · 验签、过滤、去重"]
    API -->|记录投递| DB[("MySQL · pr_review")]
    API -->|delivery ID| Q[("Redis · Arq 队列")]
    Q --> W["Arq worker"]
    W -->|按 head SHA 获取变更| G["GitHub API"]
    G -->|文件与 diff| F["Fixture · Python 变更文本"]
    C["CLI · 本地样本"] --> F
    F --> S["解析 diff · ruff 和 bandit"]
    S -->|静态发现| M["行号校验、去重、排序、封顶"]
    S --> P["组装不可信数据块"]
    P -->|显式启用或离线回放| L["LLMClient · 结构校验与重试"]
    L -->|合法发现或降级| M
    L -->|调用记录| DB
    M -->|评审与发现| DB
    DB -->|CLI| J["JSON 结果"]
    DB -->|仅真实 worker| R["校验版本和评论标记"]
    R -->|行内评论与汇总| G
    R -->|回写评论 ID 与发布时间| DB
```

### 快速验证 Compose 演示环境

需要已运行的 Docker Desktop Linux 引擎。Windows 上从桌面图标启动 Docker Desktop。确认宿主机 8000 端口空闲，第一次构建需要拉取基础镜像并安装依赖。以下命令使用独立容器网络和命名卷，无需本机的 .env、MySQL、Memurai、App 或模型凭据。

```powershell
docker compose up -d --build
docker compose ps
docker compose ps -a migrate
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
docker compose exec -T worker arq --check app.workers.tasks.WorkerSettings
docker compose exec -T api alembic current
docker compose exec -T api alembic check
docker compose exec -T api python -m app.cli review --fixture tests/fixtures/pr_001.json
```

等待 API、worker、MySQL、Redis 显示 healthy。migrate 是一次性服务，正常结束显示 Exited (0)。健康检查返回 `{"status":"ok"}`，迁移版本应为 `0002_github_app (head)`。若启动失败，先查 `docker compose logs --tail 50 migrate api worker`。

- Compose 只对宿主机开放 `127.0.0.1:8000`，内部使用 `mysql:3306` 和 `redis:6379`，不映射本机数据目录。演示口令仅供隔离的本地示例使用。
- `COMPOSE_DEMO=true` 时，worker 连接队列并提供心跳，真实 GitHub 和 LLM 客户端关闭。Webhook 固定返回 503，演示中用 CLI 验证评审。真实 PR 联调请切换到下文的本机启动方式。
- 结束时执行 `docker compose stop`，保留数据库卷。再次运行 `docker compose up -d --build` 可复用已有数据。

### 离线评测与 CI

按下文准备本机虚拟环境后，在项目根运行下列命令。无需建库或启动服务。

```powershell
.venv\Scripts\python.exe -m tests.eval.benchmark
```

[评测报告](docs/eval.md)列出总体、各类别的召回率、误报率、P95 延迟、单 PR 模型费用及可核对的漏报和误报。静态工具实际扫描样本。纯 LLM 和混合模式使用[人工模拟响应](tests/eval/replay.jsonl)，测得的回放延迟和召回率不能用来评价真实模型。真实费用和 token 待补。

[CI 工作流](.github/workflows/ci.yml)在拉取请求和推送到 main 时运行。使用 Python 3.13 安装固定依赖，检查依赖一致性，执行 ruff、pytest 和离线评测。测试只使用内存 SQLite 和进程内替身，无需 MySQL、Redis 或任何 App、LLM 密钥。

## 可选沙箱复现

阶段 4 提供独立的手动实验。默认关闭。常规 CLI、Webhook、Arq worker、Compose 和 CI 都不会启动沙箱。它只接受仓库内固定的末项越界样本与两个对照，不接受外部路径、任意命令、PR 内容或模型生成的脚本。

在 Windows 上从桌面图标启动 Docker Desktop，切到 Linux 容器并等待引擎就绪。使用项目 Python 3.13 环境，在可信版本的项目根执行下列命令。构建只从标准输入接收 Dockerfile，首次构建可能需要获取固定摘要的 Python 基础镜像。

```powershell
docker version
Get-Content -Raw Dockerfile.sandbox | docker build --network=none -t pr-doctor-sandbox:1 -
.venv\Scripts\python.exe -m app.sandbox verify --enable
docker ps -a --filter label=pr-doctor.sandbox
```

`verify` 会顺序验证错误摘要拒绝、缺陷、正常对照和超时清理。所有预期行为都得到确认时返回 `passed=true`。单独运行时将 `verify` 换成下表中的用例名。

| 用例 | 预期证据 | JSON 状态 | CLI 退出码 |
| --- | --- | --- | --- |
| `last` | 第 2 行 IndexError | `reproduced` | 0 |
| `control` | 取到末项 7 | `not_reproduced` | 0 |
| `timeout` | 睡眠超出 2 秒，终止容器 | `unverifiable` | 2 |

缺少 `--enable`、引擎、专用镜像或隔离证明时均拒绝复现。正常用例的探针上限为 4 秒。容器使用非 root 身份、只读源码与根文件系统、无网络、受限 tmpfs 和资源上限。若看到 `cleanup_unconfirmed`，先恢复引擎并用上面的过滤命令检查残留。不要把这套受控验证用于任意不可信代码。

详见[隔离验证记录](docs/sandbox-verification.md)和[复现实验记录](docs/sandbox-experiments.md)。

## 3 分钟演示脚本

**准备**　真实演示需要提前安装 App、迁移本机独立库、启动 MySQL80 与 Memurai，准备有效的 HTTPS 回调和一个尚未提交 PR 的测试分支。测试分支新增一个仅含未使用导入的 Python 文件。保留 LLM 关闭。若已运行 Compose，先执行 `docker compose stop` 释放端口。演示计时不包含首次安装和隧道配置。

| 时间 | 操作 | 核对结果 |
| --- | --- | --- |
| 0:00–0:30 | 按[启动服务](#启动服务)在两个终端启动本机 API、Arq worker，访问健康接口，在已核对回调地址的 App 中启用 Webhook | 健康接口 200，worker 连接 Memurai |
| 0:30–0:55 | 在已安装 App 的仓库从测试分支创建 PR。在 Recent Deliveries 找到 opened 事件并记录时间 | 返回 202，核对当前 head SHA |
| 0:55–1:40 | 打开 Files changed 和 Conversation，查看行内与汇总评论 | 未使用导入定位到新增行，汇总包含降级、分级数量、耗时及截断数。对照 [PR #2 行内评论](https://github.com/Jnzzz1117/pr-review-agent/pull/2#discussion_r5085596072)和[汇总评论](https://github.com/Jnzzz1117/pr-review-agent/pull/2#issuecomment-8185037535) |
| 1:40–2:20 | 对同一事件点 Redeliver，刷新评论并运行[核对 SQL](#真实-pr-验收) | 同一 SHA 的评审、发现和两类评论 ID 不变 |
| 2:20–3:00 | 展示降级标记和[离线评测报告](docs/eval.md)，解释干净对照中的误报和未知费用 | 未启用模型时无调用记录。演示结束暂停临时 Webhook，关闭隧道及服务 |

只有离线环境时，使用上面的 Compose 命令展示服务和 CLI，再打开真实 PR #2 的历史评论及[重投记录](#真实-pr-联调记录)，明确说明这些是已有联调证据。

## 本地启动与验收

以下命令在 Windows PowerShell 7 的项目根目录运行。需要 Python 3.13 和运行中的本机 MySQL 8。独立回放 CLI 无需 Redis、GitHub App、模型服务或 Docker。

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

版本为 `0002_github_app (head)`。在 MySQL 执行 `SHOW TABLES FROM pr_review;`，应看到 `review_run`、`finding`、`feedback`、`llm_call_log`、`webhook_delivery` 五张业务表，以及 Alembic 的版本表 `alembic_version`。

### 3. 回放和验证

```powershell
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_001.json
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_001.json
.venv\Scripts\python.exe -m app.cli review --fixture tests/fixtures/pr_002.json
```

pytest 只用内存 SQLite，拒绝 MySQL 与外部连接。本机模式下 CLI 和 Alembic 只接受本机 MySQL 的独立库。CLI 成功时退出码为 0，stdout 只含一个 JSON 文档，可直接管道到 `ConvertFrom-Json`。结构化日志与错误走 stderr，失败返回非零退出码。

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

## GitHub App 接入与联调

### 权限与安全边界

1. 在 [GitHub App 设置](https://github.com/settings/apps) 新建或选择由你管理的 App。仓库权限只选 Contents 只读、Pull requests 读写、Metadata 只读。只订阅 Pull request 事件，保留 Webhook 验签。
2. 将 App 安装到你有权测试的仓库，只选择这一个仓库。记录 App 设置页的 App ID 和安装管理页 URL 末尾的 installation ID，二者不同。
3. 生成 App 私钥。把 PEM 放在仅当前用户可读且不受 Git 跟踪的受限目录，仅在本机项目根 `.env` 配置路径。Webhook secret 使用随机高强度值，在 GitHub 与本地填写同一个值。任何密钥、私钥、完整请求体和请求签名都不要发到 PR 或终端日志。
4. 对照 [配置模板](.env.example) 补充本地配置，保留原有数据库地址。配置 `GITHUB_APP_ID`、`GITHUB_INSTALLATION_ID`、`GITHUB_PRIVATE_KEY_PATH`、`GITHUB_WEBHOOK_SECRET`。GitHub API 默认使用官方 HTTPS 地址。不要将含凭据的请求发给不受信任的代理或第三方 API。
5. 确认 MySQL80 和 Memurai 已运行。API 与 worker 共用 `REDIS_URL` 和 `ARQ_QUEUE_NAME`。默认使用本机 Redis 的 0 号库和独立队列 `pr-review:queue`。Redis 只供可信服务访问，不向公网开放。
6. 首次联调保留 `LLM_ENABLED=false`，并留空三个模型配置项。CLI 仍仅支持离线模型回放。仅在获准发送 PR 资料和承担费用后，才能在根目录 `.env` 同时设置 `LLM_ENABLED=true`、`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 并重启 worker。不要向公共仓库提交上述真实配置。

### 启动服务

先在项目根安装锁定版本并升级独立库。使用已有阶段 1 环境时无需重新建库。

```powershell
Get-Service MySQL80, Memurai
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip check
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\alembic.exe current
.venv\Scripts\alembic.exe check
```

分别在两个 PowerShell 窗口从项目根运行以下命令。第一个窗口启动 API，第二个窗口启动 worker。

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
.venv\Scripts\arq.exe app.workers.tasks.WorkerSettings
```

`Invoke-RestMethod http://127.0.0.1:8000/api/v1/health` 应返回 `{"status":"ok"}`。健康检查只说明 HTTP 进程可响应，不能证明队列、GitHub 权限或模型可用。

### 本地签名检查

服务启动后，在第三个 PowerShell 窗口执行。脚本使用同一份原始字节计算签名，只显示状态码。带有效签名的 ping 应返回 200，不触发评审；只改请求体的一个空格应返回 403。

```powershell
@'
import hashlib, hmac, uuid
import httpx
from app.core.config import Settings

secret = Settings().github_webhook_secret.get_secret_value()
if not secret:
    raise SystemExit("Set GITHUB_WEBHOOK_SECRET locally first")
raw = b'{"zen":"local check"}'
signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
with httpx.Client(trust_env=False, timeout=5) as client:
    for body in (raw, raw + b" "):
        headers = {"X-GitHub-Event": "ping", "X-GitHub-Delivery": str(uuid.uuid4()),
                   "X-Hub-Signature-256": signature, "Content-Type": "application/json"}
        reply = client.post("http://127.0.0.1:8000/webhooks/github", content=body, headers=headers)
        print(reply.status_code)
'@ | .venv\Scripts\python.exe -
```

### 真实 PR 验收

1. 用已获批准的 HTTPS 隧道把本机 8000 端口转发到公网。例如在本机项目虚拟环境中放置 cloudflared 后运行 `.venv\Scripts\cloudflared.exe tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8000`。在 GitHub App 设置中启用 Webhook，填入 `https://<公网域名>/webhooks/github`，启用 SSL 校验。临时隧道重启后需核对新域名。
2. 在授权测试仓库中提交一个包含新增 Python 行的测试 PR，选用无害且能触发 F401 的未使用导入。不要运行该 PR 的代码。记录 GitHub 的 delivery ID 和时间、PR 链接、head SHA、首条行内评论和汇总评论的可见时间。两类评论都应在 60 秒内出现，汇总须显示 `degraded=true`。
3. 从 App 的 Advanced → Recent Deliveries 核对 202 响应并使用 Redeliver。也可在同一 SHA 上关闭并重开测试 PR。确认没有新增行内或汇总评论，同一版本下的 review_run 和 finding 数量不变。无缺陷的 PR 应只有一条汇总。
4. 在独立库核对以下查询结果。发布结束后 `status` 仍为 `completed`，`published_at` 和 `summary_comment_id` 有值。行内候选应有 `github_comment_id`，只有汇总的发现应为空。关闭模型时该 run 没有调用记录。
5. 验收后在各自窗口按 Ctrl+C 关闭隧道、worker 和 API。移除临时回调地址或停用不再使用的 Webhook。

```sql
SELECT delivery_id, status, error, received_at FROM pr_review.webhook_delivery ORDER BY id DESC LIMIT 10;
SELECT id, repo_full_name, pr_number, head_sha, status, degraded, published_at, summary_comment_id
FROM pr_review.review_run ORDER BY id DESC LIMIT 10;
SELECT review_run_id, file_path, line, in_diff, github_comment_id
FROM pr_review.finding ORDER BY id DESC LIMIT 20;
SELECT review_run_id, model, prompt_tokens, completion_tokens, estimated_cost, latency_ms, ok, error
FROM pr_review.llm_call_log ORDER BY id DESC LIMIT 10;
```

### 真实 PR 联调记录

2026-12-29 在[测试 PR #2](https://github.com/Jnzzz1117/pr-review-agent/pull/2) 验证 GitHub App、HTTPS 回调、Memurai、Arq 和 MySQL。全程关闭 LLM。以下时间均为 UTC，GitHub 评论时间精确到秒。

| 环节 | 实测结果 |
| --- | --- |
| `pull_request.opened` | GitHub 在 12:11:18.214 投递，接口返回 202 |
| [行内评论](https://github.com/Jnzzz1117/pr-review-agent/pull/2#discussion_r5085596072) | 12:11:23，约 5 秒。新文件第 1 行的未使用导入触发 ruff F401，级别 minor |
| [汇总评论](https://github.com/Jnzzz1117/pr-review-agent/pull/2#issuecomment-8185037535) | 12:11:25，约 7 秒。共 1 条发现，`degraded=true`，评审引擎耗时 428 ms，截断 0 条 |
| 验签与重投 | 有效签名 ping 返回 200，篡改签名返回 403。GitHub 重投原事件，再用新 delivery ID 签名回放同一 SHA 两次，均返回 202 |
| 重投后核对 | 同一版本仍为 1 条评审、1 条发现、0 条模型调用。2 个不同的 delivery 均已处理，行内与汇总评论的 ID 和隐藏标记均未变 |

本次使用临时 Cloudflare Tunnel。再次联调时须先启动服务与隧道，核对新的回调地址，再启用投递。真实模型用量与计费未在本次联调中验证，自动化测试通过模拟响应验证用量解析和费用计算。

### 日志与故障排查

- 先用 `delivery_id` 关联请求和任务，再用 `run_id` 核对扫描、模型调用与评论。时间字段以 UTC 存储。日志不应包含凭据、完整请求、提示词或模型响应。
- 403 时核对两端 secret 和转发前后的原始字节。400 时核对 delivery 头、JSON 与必填字段。413 时检查 `WEBHOOK_MAX_BODY_BYTES`，默认 2 MiB。
- 503 时核对服务配置、Memurai、数据库迁移和 Redis 连接。恢复后检查投递记录并按需重新投递。202 只表示事件已受理，不代表评论已发布。
- `stale` 表示 PR 已更新。确认新 SHA 的 synchronize 事件到达。失败任务检查安装范围、私钥路径、App 权限和 worker 日志；若任务重试耗尽，可在同一 SHA 上重新打开测试 PR 触发新投递。不要手动删除评审记录。
- 模型单价以美元每百万 token 计，输入和输出单价分别取自 `LLM_INPUT_COST_PER_1M_TOKENS`、`LLM_OUTPUT_COST_PER_1M_TOKENS`。价格留空或为 0 时不估价。缺少价格或用量时不能确定实际费用，应同时在服务提供方配置支出限制。

## 目录结构

| 路径 | 职责 |
| --- | --- |
| `app/cli.py`、`app/core/` | 入口、日志与配置 |
| `app/main.py`、`app/api/`、`app/workers/` | ASGI 生命周期、Webhook、健康检查与 Arq 评审任务 |
| `app/schemas/`、`app/services/` | 数据校验、diff 解析、扫描、提示词与评审编排 |
| `app/integrations/` | GitHub App 认证与 API、真实与离线模型客户端 |
| `app/db/` | 同步数据库连接、ORM 模型与 Alembic 迁移 |
| `tests/fixtures/`、`tests/unit/` | 可回放的样本与隔离测试 |
| `tests/eval/` | 离线样本、独立模型回放、评测与报告生成 |
| `app/sandbox/`、`sandbox/` | 独立 Docker 控制器、受信任探针和受控样本 |
| `docs/` | 路线图、取舍记录、评测与沙箱实验报告 |

## GitHub 协作规则

- 仅阶段 0 初始提交可直接写入 `main`。后续从最新 `main` 创建 `feat/phase-1-local-loop`、`feat/phase-2-github-app`、`feat/phase-3-eval-hardening` 或 `feat/phase-4-sandbox-repro`，修复使用 `fix/<范围>`。
- 按 Conventional Commits 小步提交。阶段完成后推送分支并向 `main` 提 PR，附变更摘要、关键改动、实测命令与输出、手动验收步骤、风险和逐项验收清单。
- CI 在 PR 和推送到 main 时执行。CI 未通过不得请求合并。未经确认不得合并或进入下一阶段，禁止强推或重写已推送的主分支历史。
- 阶段 1–3 验收合并后依次在 `main` 打带注释的版本标签 `v0.1.0`、`v0.2.0`、`v0.3.0`。
