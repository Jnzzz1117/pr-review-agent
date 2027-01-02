# 阶段 4 隔离验证

2027-01-02 在 Windows 本机（UTC+8）使用项目 Python 3.13.17、Docker Desktop 的 Linux amd64 引擎 29.10.2、Docker CLI 29.10.2 和 cgroup v2 实测。最初连接 desktop-linux 时找不到 dockerDesktopLinuxEngine 管道。引擎就绪后再次核对服务端版本，再开始构建与实验。

## 复跑

```powershell
docker version --format '{{.Server.Os}} {{.Server.Arch}} {{.Server.Version}}'
docker info --format '{{.CgroupVersion}}'
Get-Content -Raw Dockerfile.sandbox | docker build --network=none -t pr-doctor-sandbox:1 -
docker image inspect pr-doctor-sandbox:1 --format '{{.Id}} {{.Config.User}}'
Get-FileHash sandbox/cases/*/subject.txt
.venv\Scripts\python.exe -m app.sandbox verify --enable
Get-FileHash sandbox/cases/*/subject.txt
docker ps -a --filter label=pr-doctor.sandbox
```

本次专用镜像 ID 为 `sha256:ca30434e77a5f021bec38f6a0e30e8ab982647fe9a7555cdf76b72fd8cbfa521`。基础镜像为 [Dockerfile.sandbox](../Dockerfile.sandbox) 固定摘要的 python:3.13-slim。构建没有项目目录上下文。再次构建时镜像 ID 可能变化。

## 检查与证据

| 检查 | 本次结果 |
| --- | --- |
| 身份、权限 | Docker 检查与客体核对 UID/GID 65532，NoNewPrivs=1，Seccomp=2，CapEff、CapPrm、CapBnd 均为零 |
| 文件系统 | 根目录和 /case 的 statvfs 只读标志有效。创建 new.txt、改写和删除 subject.txt 均返回 EROFS。三份文件前后 SHA-256 一致 |
| 网络 | NetworkMode=none，只有 lo。对文档保留地址 192.0.2.1 的 TCP connect 和 UDP sendto 均返回 ENETUNREACH。DNS 解析 probe.example.org. 失败。解析失败与网卡及路由检查结合判断 |
| 资源 | 容器内确认 CPU 配额比 0.5、内存 128 MiB、PID 32。Docker 限定内存与交换总量 128 MiB，/tmp 为 8 MiB 的 noexec、nosuid、nodev tmpfs |
| 其他隔离 | 未启用特权或宿主 PID，IPC 为 none，无端口映射、无 Docker socket。Docker 日志驱动为 none，仅接受固定的镜像环境变量名 |
| 预检拒绝 | 故意传入错误的预期样本摘要。容器内检查退出 20，未进入样本执行步骤 |
| 墙钟超时 | 收到 sleeping 证据后，2 秒上限触发 kill，killed=true、cleaned=true。控制器总耗时 3080 ms |
| 清理 | verify 返回 passed=true，四次均 cleaned=true。docker ps -a 以专用标签过滤后只有表头。没有创建宿主临时副本、命名卷或自定义网络，保留可复用镜像 |

实际成功探针输出为 `uid=65532 ro=create,modify,delete blocked=tcp,udp,dns`。各项中任一不满足都会在样本执行前拒绝或终止验证。完整分类与独立运行记录见[复现实验](sandbox-experiments.md)。

## 缺少 Docker 与默认关闭

省略 `--enable` 执行 `python -m app.sandbox last` 返回 `unverifiable / disabled`。另在一次性 PowerShell 子进程内将该进程的 PATH 限为系统目录，执行以下命令。未改变用户或系统设置。

```powershell
$env:PATH = "$env:SystemRoot\System32"
.venv\Scripts\python.exe -m app.sandbox last --enable
```

实测 CLI 退出 2，状态 unverifiable，原因 docker_unavailable，未创建容器，未启动任何宿主解释器来运行样本。此项测试的是找不到 CLI 的拒绝路径。没有为了测试关闭正在使用的 Docker 服务。

## 局限

检测覆盖受控用例及本机 Linux 容器配置，不能证明恶意代码绝对安全。容器共享内核，仍需信任 Docker 守护进程、镜像、探针及宿主环境。没有验证内核逃逸、旁路通道或引擎崩溃。常规 Docker 操作单次超时 8 秒，样本预算仅计算启动执行探针到结束的墙钟时间。若引擎中断，控制器可能无法证明容器已移除，此时查看 cleanup_unconfirmed 并在引擎恢复后重新核对。
