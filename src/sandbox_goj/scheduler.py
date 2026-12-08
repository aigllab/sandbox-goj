"""Go Judge 沙箱并发感知调度器 (TaskScheduler).

提供面向判题服务与智能体的限流、内存预算准入、排队与优先级调度机制:
1. 硬件自适应与容器 cgroup 感知容量配置（兼容 2核2G 等小内存服务器）
2. 单机多进程共享协调（基于 POSIX flock 租约，崩溃自动回收）
3. 优先级排队控制（INTERACTIVE > NORMAL > BATCH）与双维度准入（并发槽位 + 内存预算）
4. 异步 `schedule()` 与同步 `run_sync()` 统一受控
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from sandbox_goj.errors import CapacityError
from sandbox_goj.lazy import Lazy
from sandbox_goj.limiter import (
    POSIX_FLOCK_AVAILABLE,
    CrossProcessLimiter,
    compute_default_limits,
    scope_for_base_url,
)

T = TypeVar("T")


class TaskPriority(IntEnum):
    """任务调度优先级 (数值越小优先级越高)."""

    INTERACTIVE = 1  # 学生交互、即时代码运行
    NORMAL = 5  # 常规评测、测试用例验证
    BATCH = 10  # 离线批量判题、后台作业批改


@dataclass(order=True)
class QueuedTask:
    """排队调度任务结构体."""

    priority: int
    task_id: int
    memory_mb: int = field(default=0, compare=False)
    func: Callable[[], Awaitable[Any]] = field(default=None, compare=False)  # type: ignore[assignment]
    future: asyncio.Future = field(default=None, compare=False)  # type: ignore[assignment]


def _env_flag_disabled(name: str) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return False
    return raw.strip().lower() in ("0", "false", "no", "off")


class TaskScheduler:
    """并发与内存预算感知调度器（支持进程内与单机跨进程模式）."""

    def __init__(
        self,
        max_concurrency: Optional[int] = None,
        max_queue_size: int = 100,
        max_memory_mb: Optional[int] = None,
        shared: Optional[bool] = None,
        scope: Optional[str] = None,
        limiter_dir: Optional[str] = None,
    ) -> None:
        """初始化调度器.

        Args:
            max_concurrency: 最大并行执行沙箱任务数；未传时读取 `GO_JUDGE_CONCURRENCY_LIMIT`
                             或根据宿主机/容器 CPU 与内存自动推导。
            max_queue_size: 等待队列最大长度，超出则抛出 CapacityError 防止过载。
            max_memory_mb: 并发任务总内存预算 (MB)；未传时读取 `GO_JUDGE_MEMORY_BUDGET_MB`
                           或根据可用内存自动推导。
            shared: 是否启用单机跨进程共享限制器；默认 False（保证独立实例化隔离），
                    `default_scheduler` 与按地址隔离的客户端默认启用 True。
            scope: 跨进程共享限制器作用域标识（不同作用域之间配额互不干扰）。
            limiter_dir: 跨进程租约目录（默认读取 `GO_JUDGE_LIMITER_DIR` 或使用 `/dev/shm`）。
        """
        defaults = compute_default_limits()

        if max_concurrency is not None:
            self._max_concurrency = int(max_concurrency)
        else:
            env_limit = os.getenv("GO_JUDGE_CONCURRENCY_LIMIT")
            self._max_concurrency = (
                int(env_limit) if env_limit is not None else defaults["max_concurrency"]
            )

        if max_memory_mb is not None:
            self._max_memory_mb = int(max_memory_mb)
        else:
            env_mem = os.getenv("GO_JUDGE_MEMORY_BUDGET_MB")
            self._max_memory_mb = (
                int(env_mem) if env_mem is not None else defaults["max_memory_mb"]
            )

        if self._max_concurrency < 1 or max_queue_size < 1 or self._max_memory_mb < 1:
            raise ValueError("Concurrency, memory budget, and queue capacity must be positive")

        if shared is not None:
            use_shared = bool(shared)
        elif scope is not None or os.getenv("GO_JUDGE_LIMITER_SCOPE"):
            use_shared = not _env_flag_disabled("GO_JUDGE_SHARED_LIMITER")
        else:
            use_shared = False

        self._shared = bool(use_shared and POSIX_FLOCK_AVAILABLE)
        self._max_queue_size = int(max_queue_size)

        if self._shared:
            resolved_scope = (
                scope
                or os.getenv("GO_JUDGE_LIMITER_SCOPE")
                or scope_for_base_url(os.getenv("GO_JUDGE_API_BASE", "http://127.0.0.1:5050"))
            )
            self._scope: Optional[str] = resolved_scope
            self._cross_limiter: Optional[CrossProcessLimiter] = CrossProcessLimiter(
                max_concurrency=self._max_concurrency,
                max_memory_mb=self._max_memory_mb,
                max_queue_size=self._max_queue_size,
                scope=resolved_scope,
                limiter_dir=limiter_dir,
            )
        else:
            self._scope = scope
            self._cross_limiter = None

        self._running: Dict[int, asyncio.Task[Any]] = {}
        self._closed = False
        self._queue: Optional[asyncio.PriorityQueue[QueuedTask]] = None
        self._bound_loop: Optional[asyncio.AbstractEventLoop] = None
        self._task_counter = 0

        self._sync_cond = threading.Condition()
        self._local_in_flight = 0
        self._local_used_memory_mb = 0
        self._local_queued = 0

    def _ensure_async_primitives(self) -> None:
        """延迟初始化 asyncio 原语，并在事件循环重建后自动重新绑定."""
        loop = asyncio.get_running_loop()
        if self._queue is None or (
            self._bound_loop is not None
            and self._bound_loop is not loop
            and self._bound_loop.is_closed()
            and self._local_in_flight == 0
        ):
            self._queue = asyncio.PriorityQueue(maxsize=self._max_queue_size)
            self._bound_loop = loop

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def max_memory_mb(self) -> int:
        return self._max_memory_mb

    @property
    def shared(self) -> bool:
        return self._shared

    @property
    def scope(self) -> Optional[str]:
        return self._scope

    @property
    def in_flight(self) -> int:
        """当前正在沙箱内运行的任务数."""
        if self._cross_limiter is not None:
            return self._cross_limiter.get_state()["in_flight"]
        with self._sync_cond:
            return self._local_in_flight

    @property
    def used_memory_mb(self) -> int:
        """当前已占用的内存预算 (MB)."""
        if self._cross_limiter is not None:
            return self._cross_limiter.get_state()["used_memory_mb"]
        with self._sync_cond:
            return self._local_used_memory_mb

    @property
    def queued(self) -> int:
        """当前在队列中等待的任务数."""
        if self._cross_limiter is not None:
            return self._cross_limiter.get_state()["queued"]
        with self._sync_cond:
            async_queued = self._queue.qsize() if self._queue else 0
            return self._local_queued + async_queued

    def get_metrics(self) -> Dict[str, Any]:
        """获取调度器当前状态指标."""
        if self._cross_limiter is not None:
            state = self._cross_limiter.get_state()
            in_flight = state["in_flight"]
            used_memory_mb = state["used_memory_mb"]
            queued = state["queued"]
        else:
            with self._sync_cond:
                in_flight = self._local_in_flight
                used_memory_mb = self._local_used_memory_mb
                async_queued = self._queue.qsize() if self._queue else 0
                queued = self._local_queued + async_queued

        return {
            "max_concurrency": self._max_concurrency,
            "max_memory_mb": self._max_memory_mb,
            "in_flight": in_flight,
            "used_memory_mb": used_memory_mb,
            "queued": queued,
            "max_queue_size": self._max_queue_size,
            "shared": self._shared,
            "scope": self._scope,
        }

    def _validate_memory_budget(self, memory_mb: int) -> None:
        if memory_mb < 0:
            raise ValueError("Task memory requirement must be non-negative")
        if memory_mb > self._max_memory_mb:
            raise CapacityError(
                f"Task memory requirement ({memory_mb} MB) exceeds limiter budget ({self._max_memory_mb} MB)"
            )

    async def schedule(
        self,
        func: Callable[[], Awaitable[T]],
        priority: int = TaskPriority.NORMAL,
        timeout: Optional[float] = None,
        memory_mb: int = 0,
    ) -> T:
        """将异步任务提交到调度器并等待执行返回.

        Args:
            func: 无参异步调用函数
            priority: 任务优先级 (建议使用 TaskPriority)
            timeout: 最大总等待与执行超时时间 (秒)
            memory_mb: 本次任务预估占用的内存预算 (MB)
        """
        if self._closed:
            raise RuntimeError("Scheduler is closed")
        self._validate_memory_budget(memory_mb)

        if self._cross_limiter is not None:
            return await self._schedule_shared(func, priority, timeout, memory_mb)
        return await self._schedule_local(func, priority, timeout, memory_mb)

    async def _schedule_shared(
        self,
        func: Callable[[], Awaitable[T]],
        priority: int,
        timeout: Optional[float],
        memory_mb: int,
    ) -> T:
        assert self._cross_limiter is not None
        start = time.monotonic()
        lease = await self._cross_limiter.acquire_async(
            memory_mb=memory_mb, priority=priority, timeout=timeout
        )
        self._task_counter += 1
        task_id = self._task_counter
        current_task = asyncio.current_task()
        if current_task is not None:
            self._running[task_id] = current_task
        try:
            if self._closed:
                raise RuntimeError("Scheduler is closed")
            if timeout is not None:
                remaining = timeout - (time.monotonic() - start)
                if remaining <= 0:
                    raise asyncio.TimeoutError()
                return await asyncio.wait_for(func(), remaining)
            return await func()
        finally:
            self._running.pop(task_id, None)
            lease.release()

    async def _schedule_local(
        self,
        func: Callable[[], Awaitable[T]],
        priority: int,
        timeout: Optional[float],
        memory_mb: int,
    ) -> T:
        self._ensure_async_primitives()
        assert self._queue is not None
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()

        self._task_counter += 1
        item = QueuedTask(
            priority=priority,
            task_id=self._task_counter,
            memory_mb=memory_mb,
            func=func,
            future=future,
        )

        self._purge_cancelled()
        with self._sync_cond:
            total_queued = self._local_queued + self._queue.qsize()
            if total_queued >= self._max_queue_size:
                raise CapacityError(f"Scheduler queue is full (max: {self._max_queue_size})")
            try:
                self._queue.put_nowait(item)
            except asyncio.QueueFull as exc:
                raise CapacityError(f"Scheduler queue is full (max: {self._max_queue_size})") from exc

        self._dispatch()
        try:
            if timeout is not None:
                return await asyncio.wait_for(future, timeout)
            return await future
        finally:
            if future.cancelled():
                running = self._running.get(item.task_id)
                if running:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
                self._purge_cancelled()

    def run_sync(
        self,
        func: Callable[[], T],
        priority: int = TaskPriority.NORMAL,
        timeout: Optional[float] = None,
        memory_mb: int = 0,
    ) -> T:
        """以同步方式向限制器申请并发与内存预算租约后执行任务."""
        if self._closed:
            raise RuntimeError("Scheduler is closed")
        self._validate_memory_budget(memory_mb)

        if self._cross_limiter is not None:
            lease = self._cross_limiter.acquire_sync(
                memory_mb=memory_mb, priority=priority, timeout=timeout
            )
            try:
                if self._closed:
                    raise RuntimeError("Scheduler is closed")
                return func()
            finally:
                lease.release()

        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._sync_cond:
            if self._closed:
                raise RuntimeError("Scheduler is closed")
            async_queued = self._queue.qsize() if self._queue else 0
            can_fast_enter = (
                self._local_queued == 0
                and async_queued == 0
                and self._local_in_flight < self._max_concurrency
                and self._local_used_memory_mb + memory_mb <= self._max_memory_mb
            )
            if not can_fast_enter:
                if self._local_queued + async_queued >= self._max_queue_size:
                    raise CapacityError(f"Scheduler queue is full (max: {self._max_queue_size})")
                self._local_queued += 1
                try:
                    while True:
                        if self._closed:
                            raise RuntimeError("Scheduler is closed")
                        if (
                            self._local_in_flight < self._max_concurrency
                            and self._local_used_memory_mb + memory_mb <= self._max_memory_mb
                        ):
                            break
                        if deadline is not None:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise TimeoutError("Timed out waiting for Go Judge limiter slot")
                            self._sync_cond.wait(timeout=remaining)
                        else:
                            self._sync_cond.wait()
                finally:
                    self._local_queued -= 1

            self._local_in_flight += 1
            self._local_used_memory_mb += memory_mb

        try:
            return func()
        finally:
            with self._sync_cond:
                self._local_in_flight -= 1
                self._local_used_memory_mb -= memory_mb
                self._sync_cond.notify_all()
            if self._bound_loop is not None and not self._bound_loop.is_closed() and not self._closed:
                try:
                    self._bound_loop.call_soon_threadsafe(self._dispatch)
                except RuntimeError:
                    pass

    def _purge_cancelled(self) -> None:
        if self._queue is None:
            return
        pending = []
        while not self._queue.empty():
            entry = self._queue.get_nowait()
            self._queue.task_done()
            if not entry.future.cancelled():
                pending.append(entry)
        for entry in pending:
            self._queue.put_nowait(entry)

    def _dispatch(self) -> None:
        if self._queue is None or self._closed:
            return
        deferred = []
        blocked_min_priority: Optional[int] = None

        with self._sync_cond:
            while self._local_in_flight < self._max_concurrency and not self._queue.empty():
                item = self._queue.get_nowait()
                if item.future.cancelled():
                    self._queue.task_done()
                    continue

                if blocked_min_priority is not None and item.priority > blocked_min_priority:
                    deferred.append(item)
                    continue

                if self._local_used_memory_mb + item.memory_mb > self._max_memory_mb:
                    if blocked_min_priority is None or item.priority < blocked_min_priority:
                        blocked_min_priority = item.priority
                    deferred.append(item)
                    continue

                self._local_in_flight += 1
                self._local_used_memory_mb += item.memory_mb
                task = asyncio.create_task(self._execute_task(item))
                self._running[item.task_id] = task
                task.add_done_callback(lambda done, item=item: self._finished(item, done))

            for entry in deferred:
                self._queue.put_nowait(entry)

    async def _execute_task(self, item: QueuedTask) -> None:
        try:
            result = await item.func()
            if not item.future.done():
                item.future.set_result(result)
        except asyncio.CancelledError:
            item.future.cancel()
            raise
        except Exception as exc:
            if not item.future.done():
                item.future.set_exception(exc)

    def _finished(self, item: QueuedTask, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            item.future.cancel()
        with self._sync_cond:
            self._local_in_flight -= 1
            self._local_used_memory_mb -= item.memory_mb
            self._sync_cond.notify_all()
        self._running.pop(item.task_id, None)
        if self._queue is not None:
            self._queue.task_done()
        if not self._closed:
            self._dispatch()

    async def aclose(self) -> None:
        self._closed = True
        with self._sync_cond:
            self._sync_cond.notify_all()
        if self._queue is not None:
            while not self._queue.empty():
                item = self._queue.get_nowait()
                item.future.cancel()
                self._queue.task_done()
        tasks = list(self._running.values())
        current = asyncio.current_task()
        to_cancel = [task for task in tasks if task is not current]
        for task in to_cancel:
            task.cancel()
        if to_cancel:
            await asyncio.gather(*to_cancel, return_exceptions=True)


def _create_default_scheduler() -> TaskScheduler:
    shared = not _env_flag_disabled("GO_JUDGE_SHARED_LIMITER")
    return TaskScheduler(shared=shared)


default_scheduler = Lazy(_create_default_scheduler)
