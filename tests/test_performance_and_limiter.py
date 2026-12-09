"""连接池复用、单机多进程智能限制器、2C2G 小内存适配的专项测试."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import fake_goj
import httpx
import pytest

from sandbox_goj import (
    CapacityError,
    CrossProcessLimiter,
    GoJudgeClient,
    TaskPriority,
    TaskScheduler,
    compute_default_limits,
)
from sandbox_goj import limiter as limiter_module

requires_posix_flock = pytest.mark.skipif(
    not limiter_module.POSIX_FLOCK_AVAILABLE,
    reason="CrossProcessLimiter requires POSIX fcntl.flock",
)


def test_sync_http_client_pool_reused_and_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("GO_JUDGE_LIMITER_DIR", str(tmp_path / "limiter"))
    created_clients = []
    real_client = httpx.Client
    transport = httpx.MockTransport(fake_goj.make_handler())

    def counting_client(*args, **kwargs):
        kwargs["transport"] = transport
        client = real_client(*args, **kwargs)
        created_clients.append(client)
        return client

    monkeypatch.setattr(httpx, "Client", counting_client)

    with GoJudgeClient(base_url="http://pool.local") as client:
        assert client.get_version()["buildVersion"]
        assert client.list_files() == {}
        res = client.run_code('print("pooled")', language="python")
        assert res["stdout"] == "pooled\n"
        assert len(created_clients) == 1
        assert not created_clients[0].is_closed

    assert created_clients[0].is_closed


def test_async_http_client_pool_reused_per_loop_and_across_asyncio_run(monkeypatch, tmp_path):
    monkeypatch.setenv("GO_JUDGE_LIMITER_DIR", str(tmp_path / "limiter"))
    created_async_clients = []
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(fake_goj.make_handler())

    def counting_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        client = real_async_client(*args, **kwargs)
        created_async_clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", counting_async_client)

    scheduler = TaskScheduler(max_concurrency=4, max_memory_mb=1024, shared=False)
    client = GoJudgeClient(base_url="http://async-pool.local", scheduler=scheduler)

    async def batch_one():
        results = await asyncio.gather(
            client.a_run_code('print("1")'),
            client.a_run_code('print("2")'),
            client.a_list_files(),
        )
        assert results[0]["stdout"] == "1\n"
        assert results[1]["stdout"] == "2\n"
        assert results[2] == {}
        assert len(created_async_clients) == 1

    asyncio.run(batch_one())

    async def batch_two():
        res = await client.a_run_code('print("3")')
        assert res["stdout"] == "3\n"
        assert len(created_async_clients) == 2
        await client.aclose()

    asyncio.run(batch_two())
    asyncio.run(scheduler.aclose())


def test_cpp_low_memory_defaults_and_overrides(monkeypatch, patch_transport, tmp_path):
    monkeypatch.setenv("GO_JUDGE_LIMITER_DIR", str(tmp_path / "limiter"))
    seen_compile_cmds = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/run":
            payload = json.loads(request.content)
            cmd = payload["cmd"][0]
            if cmd["args"][0].endswith("g++"):
                seen_compile_cmds.append(cmd)
                return httpx.Response(
                    200,
                    json=[
                        {
                            "status": "Accepted",
                            "files": {"stdout": "", "stderr": ""},
                            "fileIds": {"solution": "cid"},
                        }
                    ],
                )
            return httpx.Response(
                200,
                json=[{"status": "Accepted", "files": {"stdout": "ok\n", "stderr": ""}}],
            )
        if request.method == "DELETE":
            return httpx.Response(200)
        return httpx.Response(404)

    patch_transport(handler)

    # 显式模拟 2C2G 环境参数时默认 -O2 与 384MB 编译上限
    monkeypatch.setattr(limiter_module, "detect_cpu_count", lambda: 2)
    monkeypatch.setattr(limiter_module, "detect_memory_limit_mb", lambda: 2048)

    client_2g = GoJudgeClient(base_url="http://2g.local")
    assert client_2g.cpp_opt == "-O2"
    assert client_2g.compile_memory_mb == 384
    res = client_2g.run_code("int main(){return 0;}", language="cpp")
    assert res["status"] == "Accepted"
    assert "-O2" in seen_compile_cmds[-1]["args"]
    assert seen_compile_cmds[-1]["memoryLimit"] == 384 * 1024 * 1024
    client_2g.close()

    # 支持显式或环境变量覆写 -O3 与编译内存
    monkeypatch.setenv("GO_JUDGE_CPP_OPT", "-O3")
    monkeypatch.setenv("GO_JUDGE_COMPILE_MEMORY_MB", "512")
    client_custom = GoJudgeClient(base_url="http://custom.local")
    client_custom.run_code("int main(){return 0;}", language="cpp")
    assert "-O3" in seen_compile_cmds[-1]["args"]
    assert seen_compile_cmds[-1]["memoryLimit"] == 512 * 1024 * 1024
    client_custom.close()


def test_compute_default_limits_and_cgroup_detection(monkeypatch, tmp_path):
    tier_2g = compute_default_limits(cpu_count=2, total_memory_mb=2048)
    assert tier_2g == {
        "cpu_count": 2,
        "total_memory_mb": 2048,
        "max_concurrency": 2,
        "max_memory_mb": 700,
        "compile_memory_mb": 384,
    }

    tier_4g = compute_default_limits(cpu_count=4, total_memory_mb=4096)
    assert tier_4g["max_concurrency"] == 3
    assert tier_4g["max_memory_mb"] == 2048
    assert tier_4g["compile_memory_mb"] == 512

    tier_8g = compute_default_limits(cpu_count=8, total_memory_mb=8192)
    assert tier_8g["max_concurrency"] == 7
    assert tier_8g["compile_memory_mb"] == 512

    # 验证 cgroup v2 memory.max 低于宿主机内存时优先取 cgroup 限额
    cg_mem = tmp_path / "memory.max"
    cg_mem.write_text(str(1536 * 1024 * 1024), encoding="utf-8")
    monkeypatch.setattr(limiter_module, "_detect_host_memory_mb", lambda: 16384)
    real_read_text = limiter_module._read_text

    def fake_read_text(path: Path):
        if path.as_posix() == "/sys/fs/cgroup/memory.max":
            return cg_mem.read_text(encoding="utf-8").strip()
        if path.as_posix() == "/sys/fs/cgroup/memory/memory.limit_in_bytes":
            return None
        return real_read_text(path)

    monkeypatch.setattr(limiter_module, "_read_text", fake_read_text)
    assert limiter_module.detect_memory_limit_mb() == 1536


@pytest.mark.asyncio
async def test_memory_budget_admission_and_over_limit_rejection(tmp_path):
    scheduler = TaskScheduler(
        max_concurrency=2,
        max_memory_mb=700,
        shared=True,
        scope="budget-test",
        limiter_dir=str(tmp_path),
    )

    # 单个任务超过总预算 700 MB 时立即快速拒绝，不死等
    with pytest.raises(CapacityError, match="exceeds limiter budget"):
        await scheduler.schedule(lambda: asyncio.sleep(0), memory_mb=1024)

    # 两个 384 MB 重任务不能并行（384*2 > 700），必须自动串行
    active_heavy = 0
    max_active_heavy = 0

    async def heavy_task():
        nonlocal active_heavy, max_active_heavy
        active_heavy += 1
        max_active_heavy = max(max_active_heavy, active_heavy)
        await asyncio.sleep(0.05)
        active_heavy -= 1
        return "ok"

    await asyncio.gather(
        scheduler.schedule(heavy_task, memory_mb=384),
        scheduler.schedule(heavy_task, memory_mb=384),
    )
    assert max_active_heavy == 1

    # 一个 384 MB + 一个 128 MB（合计 512 <= 700）可以安全并发
    active_mixed = 0
    max_active_mixed = 0
    both_entered = asyncio.Event()

    async def mixed_task(mem: int):
        nonlocal active_mixed, max_active_mixed
        active_mixed += 1
        max_active_mixed = max(max_active_mixed, active_mixed)
        if active_mixed == 2:
            both_entered.set()
        try:
            await asyncio.wait_for(both_entered.wait(), timeout=1.0)
        finally:
            active_mixed -= 1

    await asyncio.gather(
        scheduler.schedule(lambda: mixed_task(384), memory_mb=384),
        scheduler.schedule(lambda: mixed_task(128), memory_mb=128),
    )
    assert max_active_mixed == 2
    await scheduler.aclose()


def test_sync_run_code_limiter_enforcement_and_bypass(patch_transport, tmp_path):
    patch_transport(fake_goj.make_handler())
    scheduler = TaskScheduler(
        max_concurrency=2,
        max_memory_mb=512,
        shared=True,
        scope="sync-limiter",
        limiter_dir=str(tmp_path),
    )
    client = GoJudgeClient(base_url="http://sync.local", scheduler=scheduler, compile_memory_mb=384)

    # 非法语言在进入限制器前立即抛出 ValueError
    with pytest.raises(ValueError, match="Unsupported sandbox language"):
        client.run_code("print(1)", language="ruby", memory_limit_mb=4096)

    # 默认接入限制器：超过 512 MB 总预算直接抛 CapacityError
    with pytest.raises(CapacityError):
        client.run_code("print(1)", language="python", memory_limit_mb=768)

    # use_limiter=False 可显式绕过限制器
    bypassed = client.run_code('print("bypass")', language="python", memory_limit_mb=768, use_limiter=False)
    assert bypassed["stdout"] == "bypass\n"

    # 正常编译型请求受控执行并归还预算
    c_res = client.run_code(
        '#include <stdio.h>\nint main(void){puts("sync-c");return 0;}',
        language="c",
    )
    assert c_res["stdout"] == "sync-c\n"
    assert scheduler.get_metrics()["in_flight"] == 0
    assert scheduler.get_metrics()["used_memory_mb"] == 0
    client.close()


@requires_posix_flock
def test_cross_process_concurrency_and_memory_budget_across_workers(tmp_path):
    limiter_dir = tmp_path / "shared"
    events_file = tmp_path / "events.jsonl"
    src_dir = str(Path(__file__).resolve().parents[1] / "src")

    worker_code = """
import json, os, sys, time
from pathlib import Path
from sandbox_goj.limiter import CrossProcessLimiter

limiter_dir, scope, events_path, worker_id, mem_mb = sys.argv[1:6]
limiter = CrossProcessLimiter(
    max_concurrency=2,
    max_memory_mb=512,
    max_queue_size=32,
    scope=scope,
    limiter_dir=limiter_dir,
)
with limiter.acquire_sync(memory_mb=int(mem_mb), timeout=10.0):
    with open(events_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": time.monotonic(), "ev": "enter", "id": worker_id, "mem": int(mem_mb)}) + "\\n")
    time.sleep(0.08)
    with open(events_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": time.monotonic(), "ev": "exit", "id": worker_id, "mem": int(mem_mb)}) + "\\n")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                worker_code,
                str(limiter_dir),
                "multi-worker",
                str(events_file),
                f"w{idx}",
                "256",
            ],
            env=env,
        )
        for idx in range(4)
    ]
    for proc in procs:
        assert proc.wait(timeout=15) == 0

    events = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines()]
    events.sort(key=lambda item: (item["ts"], 0 if item["ev"] == "exit" else 1))
    active = 0
    active_mem = 0
    max_active = 0
    max_mem = 0
    for ev in events:
        if ev["ev"] == "enter":
            active += 1
            active_mem += ev["mem"]
            max_active = max(max_active, active)
            max_mem = max(max_mem, active_mem)
        else:
            active -= 1
            active_mem -= ev["mem"]

    assert max_active <= 2
    assert max_mem <= 512
    limiter = CrossProcessLimiter(
        max_concurrency=2, max_memory_mb=512, scope="multi-worker", limiter_dir=limiter_dir
    )
    assert limiter.get_state() == {"in_flight": 0, "used_memory_mb": 0, "queued": 0}


@requires_posix_flock
def test_cross_process_sigkill_self_healing(tmp_path):
    limiter_dir = tmp_path / "sigkill"
    ready_file = tmp_path / "ready.flag"
    src_dir = str(Path(__file__).resolve().parents[1] / "src")

    victim_code = """
import sys, time
from pathlib import Path
from sandbox_goj.limiter import CrossProcessLimiter

limiter_dir, scope, ready_path = sys.argv[1:4]
limiter = CrossProcessLimiter(
    max_concurrency=1,
    max_memory_mb=512,
    scope=scope,
    limiter_dir=limiter_dir,
)
lease = limiter.acquire_sync(memory_mb=384, timeout=5.0)
Path(ready_path).write_text("locked", encoding="utf-8")
while True:
    time.sleep(1.0)
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.Popen(
        [sys.executable, "-c", victim_code, str(limiter_dir), "crash-scope", str(ready_file)],
        env=env,
    )
    try:
        deadline = time.monotonic() + 5.0
        while not ready_file.exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)

        limiter = CrossProcessLimiter(
            max_concurrency=1, max_memory_mb=512, scope="crash-scope", limiter_dir=limiter_dir
        )
        assert limiter.get_state()["in_flight"] == 1
        assert limiter.get_state()["used_memory_mb"] == 384

        # 强制 SIGKILL 杀掉持有租约的子进程，模拟 Worker OOM/崩溃
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)

        # 父进程应立即自愈回收僵尸租约，无需等待超时
        t0 = time.monotonic()
        with limiter.acquire_sync(memory_mb=384, priority=TaskPriority.INTERACTIVE, timeout=1.0):
            elapsed = time.monotonic() - t0
            assert elapsed < 0.5
        assert limiter.get_state() == {"in_flight": 0, "used_memory_mb": 0, "queued": 0}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


@requires_posix_flock
def test_cross_process_priority_ordering(tmp_path):
    limiter_dir = tmp_path / "prio"
    order_file = tmp_path / "order.txt"
    ready_file = tmp_path / "holder.ready"
    src_dir = str(Path(__file__).resolve().parents[1] / "src")

    holder_code = """
import sys, time
from pathlib import Path
from sandbox_goj.limiter import CrossProcessLimiter

limiter_dir, scope, ready_path = sys.argv[1:4]
limiter = CrossProcessLimiter(max_concurrency=1, max_memory_mb=512, scope=scope, limiter_dir=limiter_dir)
with limiter.acquire_sync(memory_mb=128, priority=5, timeout=5.0):
    Path(ready_path).write_text("1", encoding="utf-8")
    time.sleep(0.25)
"""
    waiter_code = """
import sys
from pathlib import Path
from sandbox_goj.limiter import CrossProcessLimiter

limiter_dir, scope, order_path, label, prio = sys.argv[1:6]
limiter = CrossProcessLimiter(max_concurrency=1, max_memory_mb=512, scope=scope, limiter_dir=limiter_dir)
with limiter.acquire_sync(memory_mb=128, priority=int(prio), timeout=5.0):
    with open(order_path, "a", encoding="utf-8") as fh:
        fh.write(label + "\\n")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(limiter_dir), "prio-scope", str(ready_file)],
        env=env,
    )
    try:
        deadline = time.monotonic() + 5.0
        while not ready_file.exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)

        p_batch = subprocess.Popen(
            [
                sys.executable,
                "-c",
                waiter_code,
                str(limiter_dir),
                "prio-scope",
                str(order_file),
                "batch",
                str(int(TaskPriority.BATCH)),
            ],
            env=env,
        )
        time.sleep(0.04)
        p_inter = subprocess.Popen(
            [
                sys.executable,
                "-c",
                waiter_code,
                str(limiter_dir),
                "prio-scope",
                str(order_file),
                "interactive",
                str(int(TaskPriority.INTERACTIVE)),
            ],
            env=env,
        )
        assert holder.wait(timeout=5) == 0
        assert p_batch.wait(timeout=5) == 0
        assert p_inter.wait(timeout=5) == 0
        assert order_file.read_text(encoding="utf-8").splitlines() == ["interactive", "batch"]
    finally:
        for p in (holder,):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
