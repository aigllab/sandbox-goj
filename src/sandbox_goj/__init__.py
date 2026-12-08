"""Go Judge 沙箱 Python 客户端与优先级感知异步调度器。

公开入口:
- GoJudgeClient: 沙箱服务客户端（高层执行、原生执行、文件缓存、服务信息、连接池复用）
- TaskScheduler / TaskPriority: 并发与内存预算感知调度器（支持单机多进程共享限制）
- CrossProcessLimiter / compute_default_limits: 硬件自适应上限与跨进程租约协调
- run_code / a_run_code / raw_run / a_raw_run: 转发到全局懒加载单例 goj_client 的便捷函数
- SandboxError / AuthenticationError / ProtocolError / CapacityError: 异常体系
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sandbox_goj.errors import AuthenticationError, CapacityError, ProtocolError, SandboxError
from sandbox_goj.goj import GoJudgeClient, default_client as goj_client
from sandbox_goj.lazy import Lazy
from sandbox_goj.limiter import (
    CrossProcessLimiter,
    compute_default_limits,
    detect_cpu_count,
    detect_memory_limit_mb,
)
from sandbox_goj.scheduler import TaskPriority, TaskScheduler, default_scheduler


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
) -> Dict[str, Any]:
    """在沙箱中执行单段代码并返回清洗后的评测结果（使用全局默认客户端 goj_client）。

    入参、返回值与异常和 GoJudgeClient.run_code 完全一致。
    默认通过调度器执行并发与内存预算限制；如需绕过限制可传 `use_limiter=False`。

    Args:
        code: 源代码文本。
        language: 语言，支持 python/python3/py、c、cpp/c++（不区分大小写）。
        stdin: 传给程序的标准输入文本。
        time_limit_ms: CPU 时间上限（毫秒），必须为正数。
        memory_limit_mb: 内存上限（MB），必须为正数。
        clock_limit_ms: 墙钟时间上限（毫秒）；默认取 time_limit_ms 的 3 倍。
        priority: 调度优先级，数值越小越优先，建议使用 TaskPriority。
        schedule_timeout: 等待调度槽位与排队的总超时秒数；默认不限制。
        use_limiter: 是否接入限制器（默认 True）。

    Returns:
        评测结果字典，键包括 status、stdout、stderr、exit_status、
        time_ms、memory_kb、raw_result。

    Raises:
        ValueError: 语言不支持，或资源上限非正数。
        ProtocolError: 服务返回的结果结构不符合预期。
        CapacityError: 调度队列已满，或请求内存超过当前机器安全预算。
        TimeoutError: 超过 schedule_timeout 仍未获取到执行槽位。
        AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
        httpx.HTTPStatusError: 服务返回其他失败状态。
        httpx.HTTPError: 网络不可达或请求超时。
    """
    return goj_client.run_code(
        code,
        language=language,
        stdin=stdin,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        clock_limit_ms=clock_limit_ms,
        priority=priority,
        schedule_timeout=schedule_timeout,
        use_limiter=use_limiter,
    )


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
) -> Dict[str, Any]:
    """异步执行单段代码并返回评测结果（经由默认调度器 default_scheduler 排队与内存预算限流）。

    入参、返回值与异常和 GoJudgeClient.a_run_code 完全一致。

    Args:
        code: 源代码文本。
        language: 语言，支持 python/python3/py、c、cpp/c++（不区分大小写）。
        stdin: 传给程序的标准输入文本。
        time_limit_ms: CPU 时间上限（毫秒），必须为正数。
        memory_limit_mb: 内存上限（MB），必须为正数。
        clock_limit_ms: 墙钟时间上限（毫秒）；默认取 time_limit_ms 的 3 倍。
        priority: 调度优先级，数值越小越优先，建议使用 TaskPriority。
        schedule_timeout: 排队加执行的总超时秒数；默认不限制。
        use_limiter: 是否接入限制器（默认 True）。

    Returns:
        评测结果字典，键包括 status、stdout、stderr、exit_status、
        time_ms、memory_kb、raw_result。

    Raises:
        ValueError: 语言不支持，或资源上限非正数。
        ProtocolError: 服务返回的结果结构不符合预期。
        CapacityError: 调度器等待队列已满，或请求内存超过当前机器安全预算。
        asyncio.TimeoutError: 超过 schedule_timeout 仍未完成。
        RuntimeError: 调度器已关闭。
        AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
        httpx.HTTPStatusError: 服务返回其他失败状态。
        httpx.HTTPError: 网络不可达或请求超时。
    """
    return await goj_client.a_run_code(
        code,
        language=language,
        stdin=stdin,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        clock_limit_ms=clock_limit_ms,
        priority=priority,
        schedule_timeout=schedule_timeout,
        use_limiter=use_limiter,
    )


def raw_run(request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按原样提交执行请求字典，在受限沙箱中执行程序（使用全局默认客户端 goj_client）。

    入参、返回值与异常和 GoJudgeClient.raw_run 完全一致。

    Args:
        request_payload: 执行请求字典，顶层键为 cmd（命令字典列表）。
            每个命令字典的键与取值见 docs/advanced.md 的入参字典 schema。

    Returns:
        原始结果字典列表，与 cmd 中的命令一一对应，未经清洗。

    Raises:
        AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
        httpx.HTTPStatusError: 服务返回其他失败状态。
        httpx.HTTPError: 网络不可达或请求超时。
    """
    return goj_client.raw_run(request_payload)


async def a_raw_run(request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """异步按原样提交执行请求字典（不经过调度器，适合自行控制并发的调用方）。

    入参、返回值与异常和 GoJudgeClient.a_raw_run 完全一致。

    Args:
        request_payload: 执行请求字典，顶层键为 cmd（命令字典列表）。
            每个命令字典的键与取值见 docs/advanced.md 的入参字典 schema。

    Returns:
        原始结果字典列表，与 cmd 中的命令一一对应，未经清洗。

    Raises:
        AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
        httpx.HTTPStatusError: 服务返回其他失败状态。
        httpx.HTTPError: 网络不可达或请求超时。
    """
    return await goj_client.a_raw_run(request_payload)


__all__ = [
    "AuthenticationError",
    "CapacityError",
    "CrossProcessLimiter",
    "GoJudgeClient",
    "Lazy",
    "ProtocolError",
    "SandboxError",
    "TaskPriority",
    "TaskScheduler",
    "a_raw_run",
    "a_run_code",
    "compute_default_limits",
    "default_scheduler",
    "detect_cpu_count",
    "detect_memory_limit_mb",
    "goj_client",
    "main",
    "raw_run",
    "run_code",
]


def main() -> None:
    """打印 Go Judge 连接诊断信息（python -m sandbox_goj 入口）。"""
    print("sandbox_goj module is running.")
    print(f"Go Judge API Base: {goj_client.base_url}")
    metrics = default_scheduler.get_metrics()
    print(
        "Scheduler Config: "
        f"max_concurrency={metrics['max_concurrency']}, "
        f"max_memory_mb={metrics['max_memory_mb']}, "
        f"shared={metrics['shared']}"
    )
    print("Checking Go Judge connection...")
    try:
        version_info = goj_client.get_version()
        print(f"[SUCCESS] Connected to Go Judge: {version_info}")
    except Exception as exc:
        print(f"[INFO] Go Judge is not reachable currently ({exc}).")
        print("Please ensure the Go Judge server is running locally (e.g., at port 5050).")


if __name__ == "__main__":
    main()
