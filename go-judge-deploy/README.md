# sandbox-goj 本地 Go Judge 部署

本目录为 [sandbox-goj](../README.md) 提供可复现的本地 Go Judge 服务，用于开发、联调和集成测试。

服务特点：

- REST API：`http://127.0.0.1:5050`
- Prometheus 指标：`http://127.0.0.1:5052/metrics`
- 预装 Python 3、C 和 C++ 工具链
- 默认只绑定宿主回环地址
- 使用 Docker Compose、privileged 容器和 cgroup v2

Go Judge 只负责在受限环境中执行程序。它不管理业务数据，也不判断程序输出是否符合业务预期。

## 架构

```text
sandbox_goj Python 客户端 / 测试
              |
              | HTTP
              v
      go-judge Compose service
              |
              +-- Python / C / C++ 沙箱执行
              +-- /opt/data 文件缓存卷
              +-- CPU、内存、进程和输出限制
```

`sandbox_goj` 的异步调度器负责应用侧排队和并发控制；Go Judge 的 `GOJUDGE_PARALLELISM` 负责服务端同时执行上限。两者建议配置为相同数量，避免应用侧不断发送服务端无力处理的任务。

## 前置条件

- Linux 主机，Docker Engine 和 Docker Compose v2
- 支持 cgroup v2 的 Docker 配置
- 宿主机上 Docker 能使用 privileged 容器
- 端口 `5050` 和 `5052` 未被占用
- Python 开发环境使用项目的 `uv` 配置

检查环境：

```bash
docker info --format '{{.CgroupVersion}} {{.Driver}}'
docker compose version
ss -ltnp | grep -E ':(5050|5052)\b' || true
```

Go Judge 的隔离模型仍依赖宿主内核和 privileged Docker。此配置适合本地开发和可信测试，不应直接暴露到公网或用于执行不可信多租户代码。

## 快速开始

在仓库根目录同步 Python 依赖：

```bash
uv sync
```

进入部署目录并启动：

```bash
cd go-judge-deploy
cp -n .env.example .env
./scripts/up.sh
```

`up.sh` 会：

1. 补齐缺失的 `.env`
2. 校验 Compose 配置
3. 构建镜像并强制重建容器
4. 等待服务健康
5. 通过公开 `sandbox_goj` 客户端运行 smoke test

只启动服务、不运行 smoke test：

```bash
SKIP_SMOKE=1 ./scripts/up.sh
```

运行诊断：

```bash
./scripts/doctor.sh
```

## 使用 sandbox-goj

默认客户端地址与部署地址一致，因此无需额外配置：

```bash
export GO_JUDGE_API_BASE=http://127.0.0.1:5050
uv run --project .. python examples/client_quickstart.py
```

Python 代码中可以直接调用公开 API：

```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient()
print(client.get_version())

result = client.run_code('print("hello")', language="python")
print(result["status"], result["stdout"])
```

异步执行和优先级调度：

```python
import asyncio

from sandbox_goj import TaskPriority, a_run_code


async def main():
    result = await a_run_code(
        "print(1 + 2)",
        language="python",
        priority=TaskPriority.INTERACTIVE,
        schedule_timeout=5,
    )
    print(result["stdout"])


asyncio.run(main())
```

`GoJudgeClient` 同时提供 `raw_run`、`get_config` 和 `/file` 文件接口。`run_code` 返回清洗后的 `status`、`stdout`、`stderr`、耗时和内存指标；`raw_run` 则返回 Go Judge 原始响应数组。

`Accepted` 表示程序正常执行结束，不代表输出满足业务预期。调用方仍需自行比较 stdout 或执行自己的判定逻辑。

## 配置

复制 `.env.example` 为 `.env` 后修改。部署参数使用 `GOJUDGE_*`，Python 客户端参数使用 `GO_JUDGE_*`；认证 token 是两端共享的例外，统一使用 `GO_JUDGE_AUTH_TOKEN`。

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `GOJUDGE_VERSION` | `v1.13.3` | Go Judge 镜像版本 |
| `GOJUDGE_HTTP_PORT` | `5050` | 宿主 REST API 端口 |
| `GOJUDGE_MONITOR_PORT` | `5052` | 宿主 Prometheus 端口 |
| `GOJUDGE_PARALLELISM` | `8` | Go Judge 服务端并发上限 |
| `GOJUDGE_OUTPUT_LIMIT` | `64m` | 服务端输出上限 |
| `GOJUDGE_COPY_OUT_LIMIT` | `64m` | copyOut/copyOutCached 上限 |
| `GOJUDGE_FILE_TIMEOUT` | `30m` | 文件缓存保留时间 |
| `GO_JUDGE_AUTH_TOKEN` | 空 | 可选 Bearer Token，服务端和客户端共用 |
| `GOJUDGE_EXTRA_PACKAGES` | 空 | 镜像构建时额外安装的 apt 包 |
| `GOJUDGE_DATA_VOLUME` | `go-judge-data` | Docker 数据卷名 |

客户端还支持：

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `GO_JUDGE_API_BASE` | `http://127.0.0.1:5050` | Python 客户端服务地址 |
| `GO_JUDGE_CONCURRENCY_LIMIT` | `max(2, cpu_count)` | Python scheduler 应用侧并发上限 |

修改普通运行参数后：

```bash
docker compose up -d
```

修改镜像版本或额外 apt 包后：

```bash
docker compose build --pull
docker compose up -d --wait --force-recreate
```

## 认证

默认不启用认证，兼容本地回环开发。启用时在 `.env` 中设置：

```dotenv
GO_JUDGE_AUTH_TOKEN=replace-with-a-secret
```

服务端会启用 Bearer Token 验证，`sandbox_goj` 客户端会自动读取同名环境变量。也可以显式创建客户端：

```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient(auth_token="replace-with-a-secret")
```

不要把 token 写入源码或提交后的 `.env`。需要远程访问时，仍应结合 SSH 隧道、TLS 反向代理和防火墙保护，不要直接把端口绑定到 `0.0.0.0`。

## 容器访问

- 宿主程序：`http://127.0.0.1:5050`
- 加入 `go-judge-net` 的容器：`http://go-judge:5050`
- 未加入同一网络的 Linux 容器：可配置 `host.docker.internal:host-gateway`

仅在需要时加入 Compose 网络：

```yaml
services:
  app:
    environment:
      GO_JUDGE_API_BASE: http://go-judge:5050
    networks:
      - go-judge-net

networks:
  go-judge-net:
    external: true
```

如果调用容器继承了 HTTP 代理，内部 `go-judge` 主机名应加入 `NO_PROXY`。

## 运维

查看状态和日志：

```bash
docker compose ps
docker compose logs -f --tail=100 go-judge
curl -sS http://127.0.0.1:5050/version
curl -sS http://127.0.0.1:5052/metrics | head
```

重启和停止：

```bash
docker compose restart
docker compose down
docker compose down -v  # 同时删除文件缓存卷
```

缓存是临时数据，不包含业务数据库。客户端在使用 `/file` 接口后应主动删除缓存，`GOJUDGE_FILE_TIMEOUT` 只作为兜底清理机制。

## 测试

单元测试不需要 Docker：

```bash
uv run pytest -m "not integration"
```

部署 smoke test 需要运行中的服务：

```bash
uv run --project .. python scripts/smoke-test.py
```

smoke test 覆盖版本与配置、Python/C/C++ 执行、资源限制、文件缓存、并发和指标。`--strict` 会把 cgroup v2/clone3 和 `.env` 中的 Go Judge 版本不一致视为失败；普通模式仅报告兼容性警告。

## 故障排查

| 现象 | 检查方向 |
| --- | --- |
| 服务无法启动 | 运行 `./scripts/doctor.sh` 和 `docker compose logs go-judge` |
| cgroup 限制未生效 | 确认 Docker 使用 cgroup v2、容器为 privileged 模式 |
| `gcc` 找不到链接器 | 确认沙箱 env 包含 `PATH=/usr/bin:/bin` |
| 容器内返回代理错误 | 将 `go-judge,localhost,127.0.0.1` 加入 `NO_PROXY` |
| 文件缓存持续增长 | 主动删除 fileId，缩短 `GOJUDGE_FILE_TIMEOUT` |
| 调度队列过载 | 调整 `GO_JUDGE_CONCURRENCY_LIMIT` 和服务端 `GOJUDGE_PARALLELISM` |

## 文件说明

- [docker-compose.yml](docker-compose.yml)：服务、端口、卷、网络与健康检查
- [Dockerfile](Dockerfile)：Go Judge 基础镜像和编译工具链
- [.env.example](.env.example)：配置模板
- [scripts/up.sh](scripts/up.sh)：构建、启动、等待和 smoke test
- [scripts/doctor.sh](scripts/doctor.sh)：部署诊断
- [scripts/smoke-test.py](scripts/smoke-test.py)：部署能力验证
- [scripts/gjrun.py](scripts/gjrun.py)：轻量命令行调试工具
- [examples/client_quickstart.py](examples/client_quickstart.py)：公开 Python API 联调示例
- `go-judge-sandbox-v1.13.3.tar.gz`：可选镜像归档，由 Git LFS 跟踪

该镜像归档大于 GitHub 单文件普通对象上限。克隆时需要安装并初始化 Git LFS，Compose 构建不会直接使用该归档：

```bash
git lfs install
git lfs pull
```
