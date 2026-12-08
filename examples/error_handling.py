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
