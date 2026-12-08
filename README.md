# sandbox-goj

独立的 [Go Judge](https://github.com/criyle/go-judge) 沙箱 Python 客户端与优先级感知异步调度器（仅依赖 `httpx`）。

## 特性

- **双层 API**：`run_code` / `a_run_code` 快速执行 Python / C / C++ 并清洗评测结果；`raw_run` / `a_raw_run` 直接提交原生执行请求字典。
- **HTTP 连接池复用**：内置线程安全的同步连接池与事件循环感知的异步连接池，消除短连接建连与 `TIME_WAIT` 开销，支持 `with` / `async with` 生命周期管理。
- **文件缓存**：上传、列表、下载、删除，均提供同步与异步版本。
- **灵活认证**：默认不发送认证头（兼容无认证内网部署）；支持环境变量、显式令牌或自定义网关头，认证失败抛出 `AuthenticationError`。
- **单机多进程智能限制器**：`TaskScheduler` 支持跨 Worker（基于 POSIX `flock` 租约，崩溃自动回收）、硬件/cgroup 自适应并发与内存预算准入、优先级调度（`INTERACTIVE` / `NORMAL` / `BATCH`），同步 `run_code` 与异步 `a_run_code` 统一受控。
- **2核2G 小内存兼容**：按机器/容器可用内存自动封顶并发与编译预算（2G 档默认 C++ `-O2` 与 `384 MB` 编译上限）。
- **零导入副作用**：全局单例 `goj_client`、`default_scheduler` 经线程安全 `Lazy` 代理延迟初始化。

## 安装

```bash
uv add git+https://github.com/aigllab/sandbox-goj.git
# 或指定 tag
uv add git+https://github.com/aigllab/sandbox-goj.git --tag v0.1.0
```

或使用本地构建的 `.whl` 文件：

```bash
uv build
uv add dist/sandbox_goj-0.1.0-py3-none-any.whl
```

## 初始化

最小配置（读取环境变量，默认连接 `http://127.0.0.1:5050`）：

```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient()
```

常用配置（自定义地址、认证、超时与网关头）：

```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient(
    base_url="https://sandbox.example.com",
    auth_token="your-secret-token",
    timeout=30.0,
    headers={"X-Tenant-Id": "edu-001"},
)
```

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `GO_JUDGE_API_BASE` | 服务基础地址 | `http://127.0.0.1:5050` |
| `GO_JUDGE_AUTH_TOKEN` | 认证令牌（可选） | 不设置 |
| `GO_JUDGE_CONCURRENCY_LIMIT` | 默认调度器最大并发数 | 按 CPU 与可用内存自动推导（2C2G 为 `2`） |
| `GO_JUDGE_MEMORY_BUDGET_MB` | 并发任务总内存预算 (MB) | 按机器/cgroup 内存自动推导（2C2G 为 `700`） |
| `GO_JUDGE_COMPILE_MEMORY_MB` | C/C++ 编译阶段内存上限 (MB) | `384`（<=2.5G 内存）/ `512`（>=4G 内存） |
| `GO_JUDGE_CPP_OPT` | C/C++ 编译优化级别 | `-O2` |
| `GO_JUDGE_SHARED_LIMITER` | 是否启用单机跨进程共享限制器 | 启用（设为 `0` / `false` 关闭） |
| `GO_JUDGE_LIMITER_DIR` | 跨进程租约目录 | `/dev/shm/sandbox-goj`（回退系统临时目录） |
| `GO_JUDGE_MAX_CONNECTIONS` | HTTP 连接池最大连接数 | `max(16, max_concurrency * 4)` |
| `GO_JUDGE_MAX_KEEPALIVE_CONNECTIONS` | HTTP 连接池保活连接数 | `max(8, max_concurrency * 2)` |

## 快速开始

### 同步执行代码

完整示例见 [examples/quickstart_sync.py](examples/quickstart_sync.py)（CI 已验证）：

```python
# examples/quickstart_sync.py
"""同步快速上手：用 run_code 执行 Python 与 C 代码并读取评测结果。"""

from sandbox_goj import run_code


def main():
    py_result = run_code('print("Hello GoJudge")', language="python")
    print("Python:", py_result["status"], repr(py_result["stdout"]))
    print("耗时(ms):", py_result["time_ms"], "内存(kB):", py_result["memory_kb"])

    c_result = run_code(
        '#include <stdio.h>\nint main(void) { puts("Hello from C"); return 0; }',
        language="c",
    )
    print("C:", c_result["status"], repr(c_result["stdout"]))
    return {"python": py_result, "c": c_result}


if __name__ == "__main__":
    main()
```

返回字典的键（`status`、`stdout`、`stderr`、`exit_status`、`time_ms`、`memory_kb`、`raw_result`）与状态取值见 [API 参考 §8](docs/api-reference.md#8-返回值字典-schema)。

### 异步优先级执行

完整示例见 [examples/async_quickstart.py](examples/async_quickstart.py)（CI 已验证）：

```python
# examples/async_quickstart.py
"""异步快速上手：用 a_run_code 以交互优先级执行代码并设置总超时。"""

import asyncio

from sandbox_goj import TaskPriority, a_run_code


async def main():
    result = await a_run_code(
        'print("Hello Async")',
        language="python",
        priority=TaskPriority.INTERACTIVE,
        schedule_timeout=5.0,
    )
    print(result["status"], repr(result["stdout"]))
    return result


if __name__ == "__main__":
    asyncio.run(main())
```

注意：同步 `run_code` 与异步 `a_run_code` 默认均受共享限制器保护（可传 `use_limiter=False` 显式绕过）；完整优先级与异步超时调度请使用 `a_run_code`。在长期运行的服务中推荐复用 `GoJudgeClient` 实例并在退出时调用 `close()` / `await aclose()`（或使用 `with` / `async with`）。

## 文档导航

- [API 参考](docs/api-reference.md)：全部公开方法的签名、入参、返回值、异常与完整示例
- [进阶用法](docs/advanced.md)：调度器调优、原生执行入参字典、编译两阶段、错误处理策略
- [examples/](examples/)：可直接运行的完整示例（`uv run python examples/quickstart_sync.py`）
- [本地部署指南](go-judge-deploy/README.md)：Docker Compose 启动 Go Judge 服务

## 开发与测试

```bash
uv sync
uv run pytest -m "not integration"   # 单元测试与示例验证，无需真实服务
uv run ruff check src tests examples
uv build
```

连接真实服务的集成测试：先按[部署指南](go-judge-deploy/README.md)启动服务，再运行
`GO_JUDGE_API_BASE=http://127.0.0.1:5050 uv run pytest -m integration`。
