# 阶段 4 受控复现实验

2027-01-02，Windows 本机、Python 3.13.17、Docker 29.10.2，Linux amd64。使用 `pr-doctor-sandbox:1`，镜像 ID 前缀 `ca30434e77a5`。每次实验独立创建无网络、只读、非 root 的容器，限制 0.5 CPU、128 MiB 内存、32 个 PID、8 MiB 临时空间。[隔离验证记录](sandbox-verification.md)列出镜像完整 ID、构建命令、检查项和限制。

## 目标与判据

取自[阶段 3 标注](../tests/eval/cases.jsonl)的 last_item，文件 last_item.py 第 2 行，类别 bug，严重级 major。[受控样本](../sandbox/cases/last/subject.txt)使用列表长度作为下标。容器内探针调用 last([3, 7])，只将样本第 2 行抛出的 IndexError 计为复现。返回整数 7 对应本次输入未复现。其他情况均无法验证。对照和延时样本独立存放，不改动待测文件。

## 独立命令

```powershell
.venv\Scripts\python.exe -m app.sandbox last --enable
.venv\Scripts\python.exe -m app.sandbox control --enable
.venv\Scripts\python.exe -m app.sandbox timeout --enable
```

| 用例 | 状态 | 原因 | 短证据 | 探针退出码 | CLI 退出码 | 总耗时 |
| --- | --- | --- | --- | ---: | ---: | ---: |
| last | reproduced | index_out_of_range | IndexError:2 | 0 | 0 | 1421 ms |
| control | not_reproduced | expected_last_value | last=7 | 0 | 0 | 1406 ms |
| timeout | unverifiable | probe_timeout | sleeping | null | 2 | 3046 ms |

前两项探针上限各 4 秒。timeout 计划睡眠 60 秒，2 秒后触发终止，timed_out、killed 和 cleaned 均为 true。强制终止时没有正常的探针退出码。总耗时包含容器创建、检查、执行和清理。

## 独立验证与评审回归

另一次运行 `python -m app.sandbox verify --enable` 返回 passed=true。预检反例、缺陷、正常对照和超时分别耗时 1210、1404、1366、3080 ms。预检反例在执行样本前以退出码 20 拒绝。每次均确认源码摘要未变、无容器残留。

验证前后在同一本机项目环境执行 `python -m app.cli review --fixture tests/fixtures/pr_001.json`。两份 stdout 完全相同，复用了 run_id=1，保留 2 条发现，llm_called=false。同时只读核对 pr_review 中按主键排序的整表内容摘要，review_run 4 行、finding 12 行、llm_call_log 0 行，三表各自的前后摘要均一致。沙箱没有数据库或 GitHub 客户端，没有发起新的 PR 评审。本轮没有向 GitHub 重新投递事件。

结果只覆盖固定输入和已审核字节。正常对照不证明函数对其他输入正确。超时也不能归类为缺陷已经复现。
