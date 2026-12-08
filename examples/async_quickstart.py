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
