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
