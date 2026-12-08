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
