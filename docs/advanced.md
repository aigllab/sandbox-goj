# sandbox-goj 进阶用法

本文档覆盖调度器调优、原生执行入参字典、编译型语言执行流程、错误处理策略与认证配置。方法签名与逐方法参考见 [API 参考](api-reference.md)。

## 1. 调度器与优先级

### 同步与异步的执行路径

- `run_code`（同步）：默认经过限制器（`use_limiter=True`）执行并发槽位与内存预算保护，可传 `use_limiter=False` 显式绕过。
- `a_run_code`（异步）：经由调度器按优先级排队，同时受 `max_concurrency` 与 `max_memory_mb` 约束。
- `raw_run` / `a_raw_run`：均不经过调度器，并发由调用方自行控制。

### 容量配置与多 Worker 协同

- `max_concurrency`：显式传入 > 环境变量 `GO_JUDGE_CONCURRENCY_LIMIT` > 按 CPU 与可用内存自动推导。建议与服务端并发上限（部署侧 `GOJUDGE_PARALLELISM`）保持一致。
- `max_memory_mb`：显式传入 > 环境变量 `GO_JUDGE_MEMORY_BUDGET_MB` > 按宿主机/cgroup 可用内存自动推导（2核2G 档位默认 `700 MB`），防止多个重编译任务同时运行引发 OOM。
- `shared`：全局单例 `default_scheduler` 默认启用单机跨进程模式（基于 POSIX `flock` 租约文件），适用于 `uvicorn --workers N` / `gunicorn` 等单机多 Worker 部署，且 Worker 进程被 `kill -9` 后自动释放槽位。
- `max_queue_size`（默认 100）：有界队列是过载保护——队列满或单任务内存超出总预算时立即抛出 `CapacityError`。
- 异步连接池与跨事件循环复用：`GoJudgeClient` 自动按活跃事件循环管理 `httpx.AsyncClient` 连接池，支持多次 `asyncio.run(...)` 复用同一客户端实例；应用退出时调用 `close()` / `await aclose()` 释放连接。

### 优先级与超时

- `TaskPriority.INTERACTIVE = 1` / `NORMAL = 5` / `BATCH = 10`，数值越小越优先，同优先级按提交顺序执行。
- `schedule_timeout` 覆盖**排队加执行的总时长**；超时后任务被取消并抛出 `asyncio.TimeoutError`。
- 用 `get_metrics()` 观测 `in_flight` / `queued`，用 `aclose()` 在应用退出前取消并回收所有任务。

**完整示例**（对应 [examples/async_priority.py](../examples/async_priority.py)，CI 已验证）

```python
# examples/async_priority.py
"""异步优先级调度：显式调度器 + INTERACTIVE/BATCH 优先级 + 指标观测。"""

import asyncio

from sandbox_goj import GoJudgeClient, TaskPriority, TaskScheduler


async def main():
    scheduler = TaskScheduler(max_concurrency=2)
    client = GoJudgeClient(scheduler=scheduler)

    async def submit(label, code, priority):
        result = await client.a_run_code(
            code, language="python", priority=priority, schedule_timeout=10.0
        )
        print(f"{label}: {result['status']} {result['stdout']!r}")
        return result

    interactive, batch = await asyncio.gather(
        submit("interactive", 'print("interactive")', TaskPriority.INTERACTIVE),
        submit("batch", 'print("batch")', TaskPriority.BATCH),
    )
    await asyncio.sleep(0.01)  # 等待调度器完成计数回落，便于观察空闲指标
    metrics = scheduler.get_metrics()
    print("调度器指标:", metrics)
    await scheduler.aclose()
    return {"interactive": interactive, "batch": batch, "metrics": metrics}


if __name__ == "__main__":
    asyncio.run(main())
```

## 2. raw_run 入参字典 schema

`raw_run` / `a_raw_run` 的入参是一个 Python 字典，顶层只有一个键：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `cmd` | `List[Dict[str, Any]]` | 命令字典列表，按顺序执行；返回值列表与之一一对应 |

每个命令字典的键：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `args` | `List[str]` | 程序路径与参数，如 `["/usr/bin/python3", "solution.py"]` |
| `env` | `List[str]` | 环境变量，形如 `"PATH=/usr/bin:/bin"` |
| `files` | `List[Dict]` | 标准流配置：`{"content": stdin 文本}` 为标准输入；`{"name": "stdout", "max": 字节数}` 为输出收集上限 |
| `cpuLimit` | `int` | CPU 时间上限，**纳秒** |
| `clockLimit` | `int` | 墙钟时间上限，**纳秒** |
| `memoryLimit` | `int` | 内存上限，**字节** |
| `procLimit` | `int` | 最大进程 / 线程数 |
| `copyIn` | `Dict[str, Dict]` | 沙箱内文件名到内容来源的映射：`{"content": 文本}` 直接写入，`{"fileId": 文件 ID}` 引用文件缓存 |
| `copyOut` | `List[str]` | 执行后取回的文件名列表（内容出现在结果的 `files` 键中） |
| `copyOutCached` | `List[str]` | 执行后存入文件缓存的文件名列表（文件 ID 出现在结果的 `fileIds` 键中） |

返回的原始结果字典键包括：`status`（评测状态）、`exitStatus`（退出码）、`time`（CPU 耗时，纳秒）、`memory`（峰值内存，字节）、`files`（stdout / stderr 及 copyOut 文件内容）、`fileIds`（copyOutCached 产物的文件 ID）、`error`（错误描述）。

单位换算由 `run_code` 内部完成（毫秒 → 纳秒、MB → 字节）；直接使用 `raw_run` 时需要自行换算。完整字段列表见上游 [go-judge 文档](https://github.com/criyle/go-judge)。

**完整示例**（对应 [examples/raw_run_payload.py](../examples/raw_run_payload.py)，CI 已验证）

```python
# examples/raw_run_payload.py
"""原生执行：自行构造入参字典调用 raw_run / a_raw_run，读取原始结果列表。"""

import asyncio

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    payload = {
        "cmd": [
            {
                "args": ["/bin/echo", "hello raw_run"],
                "env": ["PATH=/usr/bin:/bin"],
                "files": [
                    {"content": ""},
                    {"name": "stdout", "max": 1024 * 1024},
                    {"name": "stderr", "max": 1024 * 1024},
                ],
                "cpuLimit": 1_000_000_000,
                "clockLimit": 2_000_000_000,
                "memoryLimit": 64 * 1024 * 1024,
                "procLimit": 10,
            }
        ]
    }
    results = client.raw_run(payload)
    print("同步原始结果:", results[0]["status"], repr(results[0]["files"]["stdout"]))

    async def run_async():
        return await client.a_raw_run(payload)

    async_results = asyncio.run(run_async())
    print("异步原始结果:", async_results[0]["status"])
    return {"sync": results, "async": async_results}


if __name__ == "__main__":
    main()
```

## 3. 编译型语言两阶段执行

`run_code` / `a_run_code` 对 C / C++ 自动拆分为两个阶段：

1. **编译**：`gcc -O2`（C）或 `g++ -O2 -std=c++17`（C++，可通过 `cpp_opt` / `GO_JUDGE_CPP_OPT` 设为 `-O3`），可执行文件经 `copyOutCached` 存入文件缓存。编译阶段使用 CPU 10 秒、墙钟 20 秒、自适应内存上限（<=2.5G 机器默认 `384 MB`，>=4G 默认 `512 MB`，可通过 `compile_memory_mb` / `GO_JUDGE_COMPILE_MEMORY_MB` 调整），不受 `time_limit_ms` / `memory_limit_mb` 影响。
2. **执行**：以 `copyIn` 引用缓存的可执行文件运行，应用调用方传入的资源上限；无论成败，结束后自动删除缓存的可执行文件。

编译失败时不会进入执行阶段，返回结果的 `status` 为 SDK 合成的 `"Compile Error"`，`stderr` 携带编译器输出。Python 为单阶段直接执行。

**完整示例**（对应 [examples/quickstart_sync.py](../examples/quickstart_sync.py)，CI 已验证；包含 Python 与 C 两种语言）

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

## 4. 错误处理策略

| 异常 | 含义 | 建议处理 |
| --- | --- | --- |
| `ValueError` | 入参非法（语言、资源上限、调度器容量） | 修正入参，不要重试 |
| `AuthenticationError` | 凭证无效或权限不足 | 检查令牌配置，不要盲目重试 |
| `CapacityError` | 调度器队列已满 | 退避后重试，或降低提交速率 / 增大队列容量 |
| `asyncio.TimeoutError` | 排队加执行超过总超时 | 检查服务端负载；任务已被取消，可退避重试 |
| `ProtocolError` | 服务返回结构异常 | 检查客户端与服务端版本兼容性，上报而非重试 |
| `httpx.HTTPStatusError` | 服务返回其他失败状态（如文件不存在） | 按具体情形处理；文件不存在时重新上传 |
| `httpx.HTTPError` | 网络不可达或单次调用超时 | 用 `check_health()` 探测服务，退避重试 |

注意：`check_health()` 把网络故障折叠为 `False`，但认证失败仍会抛出 `AuthenticationError`。

**完整示例**（对应 [examples/error_handling.py](../examples/error_handling.py)，CI 已验证）

```python
# examples/error_handling.py
"""错误处理：捕获 ValueError、CapacityError、超时与 AuthenticationError 四类典型异常。"""

import asyncio

from sandbox_goj import (
    AuthenticationError,
    CapacityError,
    GoJudgeClient,
    TaskScheduler,
    run_code,
)


async def _scheduler_errors():
    outcomes = {}

    # 队列已满：并发 1、队列容量 1 时，第三个任务被拒绝
    scheduler = TaskScheduler(max_concurrency=1, max_queue_size=1)
    gate = asyncio.Event()

    async def hold():
        await gate.wait()

    running = asyncio.create_task(scheduler.schedule(hold))
    await asyncio.sleep(0.01)
    queued = asyncio.create_task(scheduler.schedule(hold))
    await asyncio.sleep(0.01)
    try:
        await scheduler.schedule(hold)
    except CapacityError as exc:
        outcomes["capacity"] = str(exc)
        print("CapacityError:", exc)
    gate.set()
    await asyncio.gather(running, queued)
    await scheduler.aclose()

    # 总超时：任务执行超过 timeout 后被取消
    timeout_scheduler = TaskScheduler(max_concurrency=1)

    async def slow():
        await asyncio.sleep(5)

    try:
        await timeout_scheduler.schedule(slow, timeout=0.05)
    except asyncio.TimeoutError:
        outcomes["timeout"] = "raised"
        print("asyncio.TimeoutError: 超过总超时，任务已被取消")
    await timeout_scheduler.aclose()
    return outcomes


def main():
    outcomes = {}

    # 入参非法：不支持的语言
    try:
        run_code("print(1)", language="ruby")
    except ValueError as exc:
        outcomes["value_error"] = str(exc)
        print("ValueError:", exc)

    outcomes.update(asyncio.run(_scheduler_errors()))

    # 认证失败：无效令牌会被服务拒绝。
    # 若服务未启用认证，该调用会成功，打印提示后跳过。
    client = GoJudgeClient(auth_token="invalid-token")
    try:
        client.get_version()
        outcomes["auth"] = "not-triggered"
        print("服务未启用认证，未触发 AuthenticationError")
    except AuthenticationError as exc:
        outcomes["auth"] = "raised"
        print("AuthenticationError:", exc)
    return outcomes


if __name__ == "__main__":
    main()
```

## 5. 认证与网关自定义头

- 默认不发送认证头，兼容无认证的内网部署。
- 令牌来源：显式 `auth_token` 参数 > 环境变量 `GO_JUDGE_AUTH_TOKEN`。
- 经过网关时可用 `headers` 附加自定义鉴权头字段；若 `headers` 中已包含 `Authorization`，不会再叠加令牌。

```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient(
    base_url="https://sandbox.example.com",
    auth_token="your-secret-token",
    headers={"X-Tenant-Id": "edu-001"},
)
print(client.get_version())
```

本地部署与令牌配置见 [go-judge-deploy 部署指南](../go-judge-deploy/README.md)。不要把令牌写入源码或提交到版本库。
