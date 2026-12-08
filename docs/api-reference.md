# sandbox-goj API 参考

本文档按阅读顺序覆盖 `sandbox_goj` 的全部公开方法。每个方法包含：一句话职责、完整方法签名、入参 / 返回值 / 抛出异常说明、从 `import` 到拿到结果的完整示例。

示例代码与 [examples/](../examples/) 目录中的脚本同源，并在 CI 中通过内存模拟服务自动验证（标注 `# examples/...` 的代码块与对应文件逐字节一致）。安装与最小初始化见 [README](../README.md)；调度器调优、原生执行入参字典与错误处理策略见 [进阶用法](advanced.md)。

## 目录

1. [客户端初始化](#1-客户端初始化)
2. [高层执行](#2-高层执行)
3. [原生执行](#3-原生执行)
4. [文件缓存](#4-文件缓存)
5. [服务信息](#5-服务信息)
6. [模块级便捷函数](#6-模块级便捷函数)
7. [调度器](#7-调度器)
8. [返回值字典 schema](#8-返回值字典-schema)
9. [异常体系](#9-异常体系)
10. [懒加载单例](#10-懒加载单例)

---

## 1. 客户端初始化

### `GoJudgeClient.__init__`

创建沙箱服务客户端，配置服务地址、超时、认证与调度器。

**方法签名**

```python
def __init__(
    self,
    base_url: Optional[str] = None,
    timeout: float = 30.0,
    scheduler: Optional[TaskScheduler] = None,
    auth_token: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    max_connections: Optional[int] = None,
    max_keepalive_connections: Optional[int] = None,
    keepalive_expiry: float = 30.0,
    compile_memory_mb: Optional[int] = None,
    cpp_opt: Optional[str] = None,
) -> None
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `base_url` | `Optional[str]` | `None` | 服务基础地址；为 `None` 时读取环境变量 `GO_JUDGE_API_BASE`，未设置则用 `http://127.0.0.1:5050`；末尾斜杠自动去除 |
| `timeout` | `float` | `30.0` | 单次服务调用的超时秒数 |
| `scheduler` | `Optional[TaskScheduler]` | `None` | 并发与内存预算感知调度器；未传时使用 `default_scheduler`（或按自定义 `base_url` 自动隔离共享作用域） |
| `auth_token` | `Optional[str]` | `None` | 认证令牌；为 `None` 时读取环境变量 `GO_JUDGE_AUTH_TOKEN`；均未设置时不发送认证头（兼容无认证的内网部署） |
| `headers` | `Optional[Dict[str, str]]` | `None` | 附加请求头字段（如网关自定义鉴权头） |
| `max_connections` | `Optional[int]` | `None` | HTTP 连接池最大连接数；默认读取 `GO_JUDGE_MAX_CONNECTIONS` 或按并发自适应 |
| `max_keepalive_connections` | `Optional[int]` | `None` | HTTP 连接池保活连接数；默认读取 `GO_JUDGE_MAX_KEEPALIVE_CONNECTIONS` 或按并发自适应 |
| `keepalive_expiry` | `float` | `30.0` | 空闲长连接保活秒数 |
| `compile_memory_mb` | `Optional[int]` | `None` | C/C++ 编译内存上限 (MB)；默认随机器可用内存自适应（<=2.5G 为 `384`，>=4G 为 `512`） |
| `cpp_opt` | `Optional[str]` | `None` | C/C++ 编译优化级别；默认读取 `GO_JUDGE_CPP_OPT` 或 `"-O2"` |

**返回值**：`None`。初始化不发起任何网络调用，底层 HTTP 连接池按需惰性创建并在请求间复用；支持 `with GoJudgeClient()` / `async with GoJudgeClient()` 自动释放连接池。

**抛出异常**：参数校验不合法时抛出 `ValueError`。

**环境变量**

| 变量名 | 说明 | 默认值 |
| --- | --- | --- |
| `GO_JUDGE_API_BASE` | 服务基础地址 | `http://127.0.0.1:5050` |
| `GO_JUDGE_AUTH_TOKEN` | 认证令牌（可选） | 不设置 |
| `GO_JUDGE_CONCURRENCY_LIMIT` | 默认调度器最大并发数 | 按 CPU 与可用内存自动推导 |
| `GO_JUDGE_MEMORY_BUDGET_MB` | 并发任务总内存预算 (MB) | 按机器/cgroup 内存自动推导 |
| `GO_JUDGE_COMPILE_MEMORY_MB` | C/C++ 编译阶段内存上限 (MB) | `384` / `512` |
| `GO_JUDGE_CPP_OPT` | C/C++ 编译优化级别 | `-O2` |
| `GO_JUDGE_SHARED_LIMITER` | 是否启用单机跨进程共享限制器 | 启用（设为 `0` 关闭） |
| `GO_JUDGE_LIMITER_DIR` | 跨进程租约目录 | `/dev/shm/sandbox-goj` |

**完整示例**（对应 [examples/service_info.py](../examples/service_info.py)，CI 已验证）

```python
# examples/service_info.py
"""服务信息：版本、配置与健康检查。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    version = client.get_version()
    config = client.get_config()
    healthy = client.check_health()
    print("版本:", version)
    print("配置:", config)
    print("健康:", healthy)
    return {"version": version, "config": config, "healthy": healthy}


if __name__ == "__main__":
    main()
```

---

## 2. 高层执行

> **同步与异步的执行策略**：`run_code` 与 `a_run_code` 默认均接入限制器以保护小内存与多 Worker 部署（可通过 `use_limiter=False` 显式绕过）；其中 `a_run_code` 经由完整异步优先级队列与超时取消机制运行。

### `GoJudgeClient.run_code`

在沙箱中执行单段代码，返回清洗后的评测结果字典（默认受限制器并发与内存预算约束）。

**方法签名**

```python
def run_code(
    self,
    code: str,
    language: str = "python",
    stdin: str = "",
    time_limit_ms: int = 2000,
    memory_limit_mb: int = 128,
    clock_limit_ms: Optional[int] = None,
    priority: int = TaskPriority.NORMAL,
    schedule_timeout: Optional[float] = None,
    use_limiter: bool = True,
) -> Dict[str, Any]
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `code` | `str` | 必填 | 源代码文本 |
| `language` | `str` | `"python"` | 支持 `python` / `python3` / `py`、`c`、`cpp` / `c++`（不区分大小写） |
| `stdin` | `str` | `""` | 传给程序的标准输入文本 |
| `time_limit_ms` | `int` | `2000` | CPU 时间上限（毫秒），必须为正数 |
| `memory_limit_mb` | `int` | `128` | 内存上限（MB），必须为正数 |
| `clock_limit_ms` | `Optional[int]` | `None` | 墙钟时间上限（毫秒）；为 `None` 时取 `time_limit_ms` 的 3 倍 |
| `priority` | `int` | `TaskPriority.NORMAL` | 限制器排队优先级，数值越小越优先 |
| `schedule_timeout` | `Optional[float]` | `None` | 等待限制器槽位的超时秒数；`None` 表示不限制 |
| `use_limiter` | `bool` | `True` | 是否接入限制器 |

**返回值**：`Dict[str, Any]`，键与含义见[返回值字典 schema](#8-返回值字典-schema)。C / C++ 采用编译加执行两阶段流程，编译失败时 `status` 为 `"Compile Error"`（SDK 合成状态），`stderr` 携带编译器输出。

**抛出异常**

- `ValueError`：语言不支持，或资源上限非正数。
- `CapacityError`：调度队列已满，或任务内存需求超过当前机器安全预算。
- `TimeoutError`：等待限制器槽位超过 `schedule_timeout`。
- `ProtocolError`：服务返回的结果结构不符合预期。
- `AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`：见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/quickstart_sync.py](../examples/quickstart_sync.py)，CI 已验证；示例使用等价的模块级便捷函数 `run_code`，签名与客户端方法一致）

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

### `GoJudgeClient.a_run_code`

异步执行单段代码，任务经由调度器按优先级排队并受并发上限约束。

**方法签名**

```python
async def a_run_code(
    self,
    code: str,
    language: str = "python",
    stdin: str = "",
    time_limit_ms: int = 2000,
    memory_limit_mb: int = 128,
    clock_limit_ms: Optional[int] = None,
    priority: int = TaskPriority.NORMAL,
    schedule_timeout: Optional[float] = None,
    use_limiter: bool = True,
) -> Dict[str, Any]
```

**入参**：`code` 至 `clock_limit_ms` 与 `run_code` 完全一致，另增：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `priority` | `int` | `TaskPriority.NORMAL` | 调度优先级，数值越小越优先，见 [TaskPriority](#taskpriority) |
| `schedule_timeout` | `Optional[float]` | `None` | 排队加执行的总超时秒数；`None` 表示不限制 |
| `use_limiter` | `bool` | `True` | 是否接入调度器限制 |

**返回值**：`Dict[str, Any]`，键与 `run_code` 一致。

**抛出异常**

- `ValueError` / `ProtocolError` / `AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`：与 `run_code` 一致。
- `CapacityError`：调度器等待队列已满。
- `asyncio.TimeoutError`：超过 `schedule_timeout` 仍未完成（任务会被取消）。
- `RuntimeError`：调度器已关闭。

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

---

## 3. 原生执行

### `GoJudgeClient.raw_run`

按原样提交执行请求字典，在受限沙箱中执行程序，不做任何清洗或单位换算。

**方法签名**

```python
def raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `request_payload` | `Dict[str, Any]` | 必填 | 执行请求字典，顶层键为 `cmd`（命令字典列表）；每个命令字典的键与取值见[进阶用法 §2](advanced.md#2-raw_run-入参字典-schema) |

**返回值**：`List[Dict[str, Any]]`，原始结果字典列表，与 `cmd` 中的命令一一对应。资源用量单位为纳秒 / 字节（未换算），键结构见[进阶用法 §2](advanced.md#2-raw_run-入参字典-schema)。

**抛出异常**

- `AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`：见[异常体系](#9-异常体系)。
- 入参字典结构非法时由服务端拒绝，表现为 `httpx.HTTPStatusError`。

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

### `GoJudgeClient.a_raw_run`

异步按原样提交执行请求字典；**不经过调度器**，适合自行控制并发的调用方。

**方法签名**

```python
async def a_raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]
```

**入参**：与 `raw_run` 完全一致。

**返回值**：`List[Dict[str, Any]]`，与 `raw_run` 一致。

**抛出异常**：与 `raw_run` 一致。

**完整示例**（对应 [examples/raw_run_payload.py](../examples/raw_run_payload.py)，CI 已验证；脚本同时演示同步与异步调用）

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

---

## 4. 文件缓存

沙箱文件缓存用于预上传输入数据、复用编译产物。文件 ID（fileId）由 `upload_file` 返回，可在执行请求字典的 `copyIn` 中以 `{"fileId": ...}` 引用。缓存是临时数据，用完应主动删除。

### `GoJudgeClient.list_files`

列出沙箱文件缓存中已保存的文件。

**方法签名**

```python
def list_files(self) -> Dict[str, str]
```

**入参**：无。

**返回值**：`Dict[str, str]`，文件 ID 到文件名的映射。

**抛出异常**：`AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`，见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/file_roundtrip.py](../examples/file_roundtrip.py)，CI 已验证）

```python
# examples/file_roundtrip.py
"""文件缓存完整闭环（同步）：上传、列表、下载、删除。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    file_id = client.upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", client.list_files())
    content = client.download_file(file_id)
    print("下载内容:", content)
    client.delete_file(file_id)
    after_delete = client.list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.a_list_files`

异步列出沙箱文件缓存中已保存的文件。

**方法签名**

```python
async def a_list_files(self) -> Dict[str, str]
```

**入参**：无。

**返回值**：`Dict[str, str]`，与 `list_files` 一致。

**抛出异常**：与 `list_files` 一致。

**完整示例**（对应 [examples/file_roundtrip_async.py](../examples/file_roundtrip_async.py)，CI 已验证）

```python
# examples/file_roundtrip_async.py
"""文件缓存完整闭环（异步）：上传、列表、下载、删除。"""

import asyncio

from sandbox_goj import GoJudgeClient


async def main():
    client = GoJudgeClient()
    file_id = await client.a_upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", await client.a_list_files())
    content = await client.a_download_file(file_id)
    print("下载内容:", content)
    await client.a_delete_file(file_id)
    after_delete = await client.a_list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    asyncio.run(main())
```

### `GoJudgeClient.upload_file`

将文件保存到沙箱文件缓存，返回可在后续执行中引用的文件 ID。

**方法签名**

```python
def upload_file(self, name: str, content: Union[bytes, str]) -> str
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `name` | `str` | 必填 | 文件名（含扩展名），用于列表展示 |
| `content` | `Union[bytes, str]` | 必填 | 文件内容；传入 `str` 时自动按 UTF-8 编码 |

**返回值**：`str`，文件 ID（fileId）。可传给 `download_file` / `delete_file`，或在 `raw_run` 入参字典的 `copyIn` 中以 `{"fileId": ...}` 引用。

**抛出异常**：`AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`，见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/file_roundtrip.py](../examples/file_roundtrip.py)，CI 已验证）

```python
# examples/file_roundtrip.py
"""文件缓存完整闭环（同步）：上传、列表、下载、删除。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    file_id = client.upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", client.list_files())
    content = client.download_file(file_id)
    print("下载内容:", content)
    client.delete_file(file_id)
    after_delete = client.list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.a_upload_file`

异步将文件保存到沙箱文件缓存，返回可在后续执行中引用的文件 ID。

**方法签名**

```python
async def a_upload_file(self, name: str, content: Union[bytes, str]) -> str
```

**入参**：与 `upload_file` 完全一致。

**返回值**：`str`，文件 ID，与 `upload_file` 一致。

**抛出异常**：与 `upload_file` 一致。

**完整示例**（对应 [examples/file_roundtrip_async.py](../examples/file_roundtrip_async.py)，CI 已验证）

```python
# examples/file_roundtrip_async.py
"""文件缓存完整闭环（异步）：上传、列表、下载、删除。"""

import asyncio

from sandbox_goj import GoJudgeClient


async def main():
    client = GoJudgeClient()
    file_id = await client.a_upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", await client.a_list_files())
    content = await client.a_download_file(file_id)
    print("下载内容:", content)
    await client.a_delete_file(file_id)
    after_delete = await client.a_list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    asyncio.run(main())
```

### `GoJudgeClient.download_file`

按文件 ID 读取沙箱缓存文件的原始内容。

**方法签名**

```python
def download_file(self, file_id: str) -> bytes
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `file_id` | `str` | 必填 | `upload_file` 返回的文件 ID |

**返回值**：`bytes`，文件内容字节串。

**抛出异常**

- `httpx.HTTPStatusError`：文件不存在或服务返回其他失败状态。
- `AuthenticationError` / `httpx.HTTPError`：见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/file_roundtrip.py](../examples/file_roundtrip.py)，CI 已验证）

```python
# examples/file_roundtrip.py
"""文件缓存完整闭环（同步）：上传、列表、下载、删除。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    file_id = client.upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", client.list_files())
    content = client.download_file(file_id)
    print("下载内容:", content)
    client.delete_file(file_id)
    after_delete = client.list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.a_download_file`

异步按文件 ID 读取沙箱缓存文件的原始内容。

**方法签名**

```python
async def a_download_file(self, file_id: str) -> bytes
```

**入参**：与 `download_file` 完全一致（`file_id` 来自 `a_upload_file`）。

**返回值**：`bytes`，与 `download_file` 一致。

**抛出异常**：与 `download_file` 一致。

**完整示例**（对应 [examples/file_roundtrip_async.py](../examples/file_roundtrip_async.py)，CI 已验证）

```python
# examples/file_roundtrip_async.py
"""文件缓存完整闭环（异步）：上传、列表、下载、删除。"""

import asyncio

from sandbox_goj import GoJudgeClient


async def main():
    client = GoJudgeClient()
    file_id = await client.a_upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", await client.a_list_files())
    content = await client.a_download_file(file_id)
    print("下载内容:", content)
    await client.a_delete_file(file_id)
    after_delete = await client.a_list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    asyncio.run(main())
```

### `GoJudgeClient.delete_file`

按文件 ID 删除沙箱缓存文件，释放缓存空间。

**方法签名**

```python
def delete_file(self, file_id: str) -> None
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `file_id` | `str` | 必填 | `upload_file` 返回的文件 ID |

**返回值**：`None`。

**抛出异常**

- `httpx.HTTPStatusError`：文件不存在或服务返回其他失败状态。
- `AuthenticationError` / `httpx.HTTPError`：见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/file_roundtrip.py](../examples/file_roundtrip.py)，CI 已验证）

```python
# examples/file_roundtrip.py
"""文件缓存完整闭环（同步）：上传、列表、下载、删除。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    file_id = client.upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", client.list_files())
    content = client.download_file(file_id)
    print("下载内容:", content)
    client.delete_file(file_id)
    after_delete = client.list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.a_delete_file`

异步按文件 ID 删除沙箱缓存文件，释放缓存空间。

**方法签名**

```python
async def a_delete_file(self, file_id: str) -> None
```

**入参**：与 `delete_file` 完全一致（`file_id` 来自 `a_upload_file`）。

**返回值**：`None`。

**抛出异常**：与 `delete_file` 一致。

**完整示例**（对应 [examples/file_roundtrip_async.py](../examples/file_roundtrip_async.py)，CI 已验证）

```python
# examples/file_roundtrip_async.py
"""文件缓存完整闭环（异步）：上传、列表、下载、删除。"""

import asyncio

from sandbox_goj import GoJudgeClient


async def main():
    client = GoJudgeClient()
    file_id = await client.a_upload_file("data.txt", "10 20\n")
    print("已上传:", file_id)
    print("文件列表:", await client.a_list_files())
    content = await client.a_download_file(file_id)
    print("下载内容:", content)
    await client.a_delete_file(file_id)
    after_delete = await client.a_list_files()
    print("删除后列表:", after_delete)
    return {"file_id": file_id, "content": content, "after_delete": after_delete}


if __name__ == "__main__":
    asyncio.run(main())
```

---

## 5. 服务信息

### `GoJudgeClient.get_version`

获取沙箱服务的编译器与 Go 运行时版本信息。

**方法签名**

```python
def get_version(self) -> Dict[str, Any]
```

**入参**：无。

**返回值**：`Dict[str, Any]`，版本信息字典（如 `buildVersion` 等键，具体以服务版本为准）。

**抛出异常**：`AuthenticationError` / `httpx.HTTPStatusError` / `httpx.HTTPError`，见[异常体系](#9-异常体系)。

**完整示例**（对应 [examples/service_info.py](../examples/service_info.py)，CI 已验证）

```python
# examples/service_info.py
"""服务信息：版本、配置与健康检查。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    version = client.get_version()
    config = client.get_config()
    healthy = client.check_health()
    print("版本:", version)
    print("配置:", config)
    print("健康:", healthy)
    return {"version": version, "config": config, "healthy": healthy}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.get_config`

获取沙箱服务配置与支持的运行参数。

**方法签名**

```python
def get_config(self) -> Dict[str, Any]
```

**入参**：无。

**返回值**：`Dict[str, Any]`，服务配置字典（如并发上限、文件缓存保留时间等，具体以服务版本为准）。

**抛出异常**：与 `get_version` 一致。

**完整示例**（对应 [examples/service_info.py](../examples/service_info.py)，CI 已验证）

```python
# examples/service_info.py
"""服务信息：版本、配置与健康检查。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    version = client.get_version()
    config = client.get_config()
    healthy = client.check_health()
    print("版本:", version)
    print("配置:", config)
    print("健康:", healthy)
    return {"version": version, "config": config, "healthy": healthy}


if __name__ == "__main__":
    main()
```

### `GoJudgeClient.check_health`

检查沙箱服务是否可连通。

**方法签名**

```python
def check_health(self) -> bool
```

**入参**：无。

**返回值**：`bool`。服务可达时返回 `True`；网络故障（不可达、超时等）时返回 `False`，**不抛出网络异常**。

**抛出异常**

- `AuthenticationError`：认证失败不视为网络不可达，直接抛出。

**完整示例**（对应 [examples/service_info.py](../examples/service_info.py)，CI 已验证）

```python
# examples/service_info.py
"""服务信息：版本、配置与健康检查。"""

from sandbox_goj import GoJudgeClient


def main():
    client = GoJudgeClient()
    version = client.get_version()
    config = client.get_config()
    healthy = client.check_health()
    print("版本:", version)
    print("配置:", config)
    print("健康:", healthy)
    return {"version": version, "config": config, "healthy": healthy}


if __name__ == "__main__":
    main()
```

---

## 6. 模块级便捷函数

以下函数转发到全局懒加载单例 `goj_client`（见[懒加载单例](#10-懒加载单例)），签名与对应客户端方法完全一致，适合无需自定义客户端配置的场景。需要自定义地址、认证或调度器时，请显式创建 `GoJudgeClient`。

### `sandbox_goj.run_code`

在沙箱中执行单段代码并返回清洗后的评测结果（使用全局默认客户端 `goj_client`，默认接入共享限制器）。

**方法签名**

```python
def run_code(
    code: str,
    language: str = "python",
    stdin: str = "",
    time_limit_ms: int = 2000,
    memory_limit_mb: int = 128,
    clock_limit_ms: Optional[int] = None,
    priority: int = TaskPriority.NORMAL,
    schedule_timeout: Optional[float] = None,
    use_limiter: bool = True,
) -> Dict[str, Any]
```

**入参 / 返回值 / 抛出异常**：与 [`GoJudgeClient.run_code`](#gojudgeclientrun_code) 完全一致。

**完整示例**（对应 [examples/quickstart_sync.py](../examples/quickstart_sync.py)，CI 已验证）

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

### `sandbox_goj.a_run_code`

异步执行单段代码并返回评测结果（经由默认调度器 `default_scheduler` 排队与限流）。

**方法签名**

```python
async def a_run_code(
    code: str,
    language: str = "python",
    stdin: str = "",
    time_limit_ms: int = 2000,
    memory_limit_mb: int = 128,
    clock_limit_ms: Optional[int] = None,
    priority: int = TaskPriority.NORMAL,
    schedule_timeout: Optional[float] = None,
    use_limiter: bool = True,
) -> Dict[str, Any]
```

**入参 / 返回值 / 抛出异常**：与 [`GoJudgeClient.a_run_code`](#gojudgeclienta_run_code) 完全一致。

**完整示例**（对应 [examples/async_quickstart.py](../examples/async_quickstart.py)，CI 已验证）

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

### `sandbox_goj.raw_run`

按原样提交执行请求字典，在受限沙箱中执行程序（使用全局默认客户端）。

**方法签名**

```python
def raw_run(request_payload: Dict[str, Any]) -> List[Dict[str, Any]]
```

**入参 / 返回值 / 抛出异常**：与 [`GoJudgeClient.raw_run`](#gojudgeclientraw_run) 完全一致。

**完整示例**（对应 [examples/raw_run_payload.py](../examples/raw_run_payload.py)，CI 已验证；脚本使用显式客户端，把 `client.raw_run(payload)` 换成 `raw_run(payload)` 即为模块级用法）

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

### `sandbox_goj.a_raw_run`

异步按原样提交执行请求字典（不经过调度器）。

**方法签名**

```python
async def a_raw_run(request_payload: Dict[str, Any]) -> List[Dict[str, Any]]
```

**入参 / 返回值 / 抛出异常**：与 [`GoJudgeClient.a_raw_run`](#gojudgeclienta_raw_run) 完全一致。

**完整示例**（对应 [examples/raw_run_payload.py](../examples/raw_run_payload.py)，CI 已验证；脚本同时演示同步与异步调用）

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

---

## 7. 调度器

`TaskScheduler` 为异步任务提供并发限流、优先级排队与过载保护。`a_run_code` 默认经由全局单例 `default_scheduler`；也可以显式创建调度器并传给 `GoJudgeClient(scheduler=...)`。

### `TaskScheduler.__init__`

创建调度器，配置并发上限与等待队列容量。

**方法签名**

```python
def __init__(
    self,
    max_concurrency: Optional[int] = None,
    max_queue_size: int = 100,
    max_memory_mb: Optional[int] = None,
    shared: Optional[bool] = None,
    scope: Optional[str] = None,
    limiter_dir: Optional[str] = None,
) -> None
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `max_concurrency` | `Optional[int]` | `None` | 最大并行任务数；为 `None` 时读取 `GO_JUDGE_CONCURRENCY_LIMIT` 或按 CPU/内存自动推导 |
| `max_queue_size` | `int` | `100` | 等待队列最大长度，超出则拒绝新任务 |
| `max_memory_mb` | `Optional[int]` | `None` | 并发任务总内存预算 (MB)；为 `None` 时读取 `GO_JUDGE_MEMORY_BUDGET_MB` 或按机器/cgroup 内存自动推导 |
| `shared` | `Optional[bool]` | `None` | 是否启用单机跨进程共享限制器；显式实例化默认 `False`，`default_scheduler` 默认 `True` |
| `scope` | `Optional[str]` | `None` | 跨进程限制器作用域标识（不同 `base_url` 自动隔离） |
| `limiter_dir` | `Optional[str]` | `None` | 跨进程租约目录；默认读取 `GO_JUDGE_LIMITER_DIR` 或使用 `/dev/shm/sandbox-goj` |

**返回值**：`None`。初始化不绑定事件循环；队列在首次 `schedule` 时惰性创建。

**抛出异常**

- `ValueError`：`max_concurrency` 或 `max_queue_size` 小于 1。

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

### `TaskScheduler.schedule`

将异步任务提交到调度器，按优先级排队并等待执行返回。

**方法签名**

```python
async def schedule(
    self,
    func: Callable[[], Awaitable[T]],
    priority: int = TaskPriority.NORMAL,
    timeout: Optional[float] = None,
    memory_mb: int = 0,
) -> T
```

**入参**

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `func` | `Callable[[], Awaitable[T]]` | 必填 | 无参异步调用函数（返回 awaitable 的可调用对象） |
| `priority` | `int` | `TaskPriority.NORMAL` | 数值越小越优先；同优先级按提交顺序执行 |
| `timeout` | `Optional[float]` | `None` | 排队加执行的总超时秒数；`None` 表示不限制 |
| `memory_mb` | `int` | `0` | 本次任务预估占用的内存预算 (MB)；超过总预算时立即抛 `CapacityError` |

**返回值**：`T`，即 `func` 的返回值。

**抛出异常**

- `CapacityError`：等待队列已满，任务被拒绝。
- `RuntimeError`：调度器已关闭。
- `asyncio.TimeoutError`：超过 `timeout` 仍未完成（任务会被取消）。
- `asyncio.CancelledError`：调用方被取消时向上传播。
- `func` 内部抛出的任何异常原样传播。

**完整示例**（对应 [examples/error_handling.py](../examples/error_handling.py)，CI 已验证；其中排队与超时演示直接调用 `schedule`）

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

### `TaskScheduler.get_metrics`

获取调度器当前状态指标。

**方法签名**

```python
def get_metrics(self) -> Dict[str, Any]
```

**入参**：无。

**返回值**：`Dict[str, Any]`，键包括：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `max_concurrency` | `int` | 并发上限 |
| `max_memory_mb` | `int` | 并发内存预算上限 (MB) |
| `in_flight` | `int` | 正在运行的任务数 |
| `used_memory_mb` | `int` | 当前已占用内存预算 (MB) |
| `queued` | `int` | 排队等待的任务数 |
| `max_queue_size` | `int` | 队列容量 |
| `shared` | `bool` | 是否处于单机跨进程共享模式 |
| `scope` | `Optional[str]` | 跨进程作用域标识 |

**抛出异常**：无。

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

### `TaskScheduler.aclose`

关闭调度器：取消所有排队与正在运行的任务并等待其退出。

**方法签名**

```python
async def aclose(self)
```

**入参**：无。

**返回值**：无。关闭后再调用 `schedule` 会抛出 `RuntimeError`。

**抛出异常**：无（被取消任务的异常在内部吞并）。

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

### 只读属性

| 属性 | 类型 | 说明 |
| --- | --- | --- |
| `max_concurrency` | `int` | 允许同时运行的最大任务数 |
| `in_flight` | `int` | 当前正在运行的任务数 |
| `queued` | `int` | 当前在队列中等待的任务数 |

### `TaskPriority`

任务调度优先级枚举（`IntEnum`），**数值越小优先级越高**，同优先级按提交顺序执行。

| 成员 | 值 | 典型场景 |
| --- | --- | --- |
| `TaskPriority.INTERACTIVE` | `1` | 学生交互、即时代码运行 |
| `TaskPriority.NORMAL` | `5` | 常规评测、测试用例验证 |
| `TaskPriority.BATCH` | `10` | 离线批量判题、后台作业批改 |

---

## 8. 返回值字典 schema

`run_code` / `a_run_code` 返回清洗后的评测结果字典：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `status` | `str` | 评测状态，取值见下表 |
| `stdout` | `str` | 标准输出文本（沙箱侧上限 1 MB） |
| `stderr` | `str` | 标准错误文本；为空时回退到原始结果的 `error` 字段 |
| `exit_status` | `Optional[int]` | 进程退出码；缺失时为 `None` |
| `time_ms` | `Optional[float]` | CPU 耗时（毫秒，保留两位小数）；缺失时为 `None` |
| `memory_kb` | `Optional[float]` | 峰值内存（KB，保留两位小数）；缺失时为 `None` |
| `raw_result` | `Dict[str, Any]` | 未清洗的原始结果字典（单位为纳秒 / 字节） |

**`status` 取值**

| 值 | 含义 |
| --- | --- |
| `Accepted` | 程序正常执行结束。**只代表正常结束，不代表输出正确**，调用方仍需自行比较 stdout |
| `Compile Error` | 编译失败（SDK 合成状态，仅 C / C++），`stderr` 携带编译器输出 |
| `Time Limit Exceeded` | 超过 CPU 或墙钟时间上限 |
| `Memory Limit Exceeded` | 超过内存上限 |
| `Output Limit Exceeded` | 输出超过上限 |
| `Runtime Error` | 运行时错误 |
| `Nonzero Exit Status` | 进程以非零退出码结束 |
| `Signalled` | 进程被信号终止 |
| `Dangerous Syscall` | 触发受限系统调用 |
| `Internal Error` | 沙箱服务内部错误 |
| `File Error` | 文件操作失败 |

`raw_run` / `a_raw_run` 返回**原始结果字典列表**，不做清洗：键包括 `status`、`exitStatus`、`time`（纳秒）、`memory`（字节）、`files`（stdout / stderr 文本字典）、`fileIds`（缓存产物 ID）等，详见[进阶用法 §2](advanced.md#2-raw_run-入参字典-schema)。

---

## 9. 异常体系

自定义异常均继承 `SandboxError`，并携带稳定的类属性 `code` 作为机器可读错误标识：

| 异常类 | `code` | 触发条件 |
| --- | --- | --- |
| `SandboxError` | `sandbox_error` | 所有沙箱客户端与调度器异常的基类 |
| `AuthenticationError` | `authentication_error` | 服务拒绝认证（凭证无效或权限不足） |
| `ProtocolError` | `protocol_error` | 服务返回的结果结构不符合预期（缺失状态、非法指标、空结果等） |
| `CapacityError` | `capacity_error` | 调度器等待队列已满 |

**会向调用方传播的第三方 / 内置异常**

| 异常 | 来源 | 典型场景 |
| --- | --- | --- |
| `httpx.HTTPStatusError` | 服务返回认证失败之外的失败状态 | 文件不存在、入参字典非法、服务端错误 |
| `httpx.ConnectError` / `httpx.TimeoutException` 等（`httpx.HTTPError` 子类） | 网络层 | 服务不可达、单次调用超过 `timeout` |
| `asyncio.TimeoutError` | 调度器 | `a_run_code` / `schedule` 超过总超时 |
| `RuntimeError` | 调度器 | 调度器已关闭后继续提交任务 |
| `ValueError` | 入参校验 | 语言不支持、资源上限非正数、调度器容量小于 1 |

错误处理策略与重试建议见[进阶用法 §4](advanced.md#4-错误处理策略)。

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

---

## 10. 懒加载单例

`goj_client`（`GoJudgeClient`）与 `default_scheduler`（`TaskScheduler`）是 `Lazy` 代理对象：

- **导入无副作用**：`import sandbox_goj` 不创建客户端、不发起网络调用、不绑定事件循环。
- **首次访问才实例化**：第一次属性访问或调用时，通过线程安全双检锁执行工厂函数，之后复用同一实例。
- **转发语义**：属性读写、调用、布尔求值与 `repr` 均转发到实例化后的对象。

```python
from sandbox_goj import goj_client

# 首次属性访问时才真正创建 GoJudgeClient
print(goj_client.base_url)
```

注意：单例的配置来自环境变量（见[客户端初始化](#1-客户端初始化)）。需要自定义配置时，显式创建 `GoJudgeClient` 而不是修改单例。
