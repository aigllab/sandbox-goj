"""Go Judge 沙箱并发感知调度器 (TaskScheduler).

提供面向教育智能体和评测任务的限流、排队与优先级调度机制:
1. 动态感知与自适应容量配置 (基于系统 CPU 核心数或环境变量)
2. 优先级排队控制 (优先保证学生即时交互，批量用例/背景判题排队)
3. 实时并发状态与指标观测 (in_flight 正在运行数, queued 排队等待数)
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from sandbox_goj.errors import CapacityError
from sandbox_goj.lazy import Lazy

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
    func: Callable[[], Awaitable[Any]] = field(compare=False)
    future: asyncio.Future = field(compare=False)


class TaskScheduler:
    """并发感知与限流调度器."""

    def __init__(
        self,
        max_concurrency: Optional[int] = None,
        max_queue_size: int = 100,
    ) -> None:
        """初始化调度器.

        Args:
            max_concurrency: 最大并行执行沙箱任务数。如果不传，自动依据环境变量
                             `GO_JUDGE_CONCURRENCY_LIMIT` 或宿主机 CPU 核心数计算。
            max_queue_size: 等待队列最大长度，超出则拒绝以防止过载。

        Raises:
            ValueError: max_concurrency 或 max_queue_size 小于 1。
        """
        # 自动探测容量: 优先环境变量，其次系统核心数 (保留保底值 4)
        if max_concurrency is not None:
            self._max_concurrency = max_concurrency
        else:
            env_limit = os.getenv("GO_JUDGE_CONCURRENCY_LIMIT")
            if env_limit is not None:
                self._max_concurrency = int(env_limit)
            else:
                cpu_count = os.cpu_count() or 4
                self._max_concurrency = max(2, cpu_count)

        if self._max_concurrency < 1 or max_queue_size < 1:
            raise ValueError("Concurrency and queue capacity must be positive")
        self._running = {}
        self._closed = False
        self._max_queue_size = max_queue_size
        self._queue: Optional[asyncio.PriorityQueue[QueuedTask]] = None
        self._in_flight = 0
        self._task_counter = 0

    def _ensure_async_primitives(self) -> None:
        """延迟初始化 asyncio 原语，确保绑定在当前运行的事件循环中."""
        if self._queue is None:
            self._queue = asyncio.PriorityQueue(maxsize=self._max_queue_size)

    @property
    def max_concurrency(self) -> int:
        """允许同时运行的最大任务数."""
        return self._max_concurrency

    @property
    def in_flight(self) -> int:
        """当前正在沙箱内运行的任务数."""
        return self._in_flight

    @property
    def queued(self) -> int:
        """当前在队列中等待的任务数."""
        return self._queue.qsize() if self._queue else 0

    def get_metrics(self) -> Dict[str, Any]:
        """获取调度器当前状态指标.

        Returns:
            指标字典，键包括 max_concurrency（并发上限）、in_flight（正在运行数）、
            queued（排队等待数）、max_queue_size（队列容量）。
        """
        return {
            "max_concurrency": self._max_concurrency,
            "in_flight": self._in_flight,
            "queued": self.queued,
            "max_queue_size": self._max_queue_size,
        }

    async def schedule(
        self,
        func: Callable[[], Awaitable[T]],
        priority: int = TaskPriority.NORMAL,
        timeout: Optional[float] = None,
    ) -> T:
        """将异步任务提交到调度器，按优先级排队并等待执行返回.

        Args:
            func: 无参异步调用函数（返回 awaitable 的可调用对象）。
            priority: 任务优先级，数值越小越优先 (建议使用 TaskPriority)；
                      同优先级按提交顺序执行。
            timeout: 排队加执行的总超时秒数；默认不限制。

        Returns:
            func 的返回值。

        Raises:
            CapacityError: 等待队列已满，任务被拒绝。
            RuntimeError: 调度器已关闭。
            asyncio.TimeoutError: 超过 timeout 仍未完成（任务会被取消）。
            asyncio.CancelledError: 调用方被取消时向上传播。
        """
        self._ensure_async_primitives()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()

        self._task_counter += 1
        item = QueuedTask(
            priority=priority,
            task_id=self._task_counter,
            func=func,
            future=future,
        )

        if getattr(self, "_closed", False):
            raise RuntimeError("Scheduler is closed")
        self._purge_cancelled()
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

    def _purge_cancelled(self):
        pending = []
        while not self._queue.empty():
            entry = self._queue.get_nowait()
            self._queue.task_done()
            if not entry.future.cancelled():
                pending.append(entry)
        for entry in pending:
            self._queue.put_nowait(entry)

    def _dispatch(self):
        while self._in_flight < self._max_concurrency and not self._queue.empty():
            item = self._queue.get_nowait()
            if item.future.cancelled():
                self._queue.task_done()
                continue
            self._in_flight += 1
            task = asyncio.create_task(self._execute_task(item))
            self._running[item.task_id] = task
            task.add_done_callback(lambda done, item=item: self._finished(item, done))

    async def _execute_task(self, item):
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

    def _finished(self, item, task):
        if task.cancelled():
            item.future.cancel()
        self._in_flight -= 1
        self._running.pop(item.task_id, None)
        self._queue.task_done()
        if not self._closed:
            self._dispatch()

    async def aclose(self):
        """关闭调度器：取消所有排队与正在运行的任务并等待其退出.

        关闭后再调用 schedule 会抛出 RuntimeError。
        """
        self._closed = True
        if self._queue is not None:
            while not self._queue.empty():
                item = self._queue.get_nowait()
                item.future.cancel()
                self._queue.task_done()
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


default_scheduler = Lazy(TaskScheduler)
