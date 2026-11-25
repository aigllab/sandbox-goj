# sandbox-goj

独立的 [Go Judge](https://github.com/criyle/go-judge) 沙箱 Python 客户端与优先级感知异步调度器（仅依赖 `httpx`）。

## 特性

- **双层 API**：既支持 `raw_run` / `a_raw_run` 透传原生 `/run` 载荷，也提供 `run_code` / `a_run_code` 快速执行 Python / C / C++。
- **文件管理接口**：完整支持 `/file` 端点（`list_files`、`upload_file`、`download_file`、`delete_file` 及异步 `a_*` 版本）。
- **向后/向前兼容认证**：默认不发送认证头（兼容内网无认证集群）；支持通过 `GO_JUDGE_AUTH_TOKEN`、显式 `auth_token` 或自定义 `headers` 接入受保护网关，遇到 `401`/`403` 抛出 `AuthenticationError`。
- **优先级并发调度**：内置 `TaskScheduler`（`INTERACTIVE` / `NORMAL` / `BATCH`），支持环境变量或 CPU 核数自适应并发、有界队列保护（`CapacityError`）与延迟事件循环绑定。
- **零导入副作用**：全局单例 `goj_client`、`default_scheduler` 均通过线程安全双检锁 `Lazy` 代理延迟初始化。

## 安装

通过 Git 安装：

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

## 快速开始

### 1. 同步执行代码
```python
from sandbox_goj import run_code

res = run_code('print("Hello GoJudge")', language="python")
print(res["status"], res["stdout"])
```

### 2. 异步优先级调度
```python
import asyncio
from sandbox_goj import TaskPriority, a_run_code

async def main():
    res = await a_run_code(
        "print(1 + 2)",
        language="python",
        priority=TaskPriority.INTERACTIVE,
        schedule_timeout=5.0,
    )
    print(res["stdout"])

asyncio.run(main())
```

### 3. 带认证与自定义网关头
```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient(
    base_url="https://sandbox.example.com",
    auth_token="your-secret-token",
    headers={"X-Tenant-Id": "edu-001"},
)
print(client.get_version())
```

### 4. `/file` 文件预上传与复用
```python
from sandbox_goj import GoJudgeClient

client = GoJudgeClient()
file_id = client.upload_file("data.txt", "10 20\n")
print(client.list_files())
client.delete_file(file_id)
```

## 环境变量

| 变量名 | 说明 | 默认值 |
| --- | --- | --- |
| `GO_JUDGE_API_BASE` | Go Judge 服务地址 | `http://127.0.0.1:5050` |
| `GO_JUDGE_AUTH_TOKEN` | Bearer Token（可选） | 不设置 |
| `GO_JUDGE_CONCURRENCY_LIMIT` | 调度器最大并发数 | `max(2, cpu_count)` |

## 开发与测试

```bash
uv sync
uv run pytest -m "not integration"
uv run ruff check src tests
uv build
```
