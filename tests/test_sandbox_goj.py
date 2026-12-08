"""Standalone unit tests for sandbox-goj."""

import asyncio
import json

import httpx
import pytest

from sandbox_goj import (
    AuthenticationError,
    CapacityError,
    GoJudgeClient,
    Lazy,
    ProtocolError,
    TaskPriority,
    TaskScheduler,
    default_scheduler,
)


def _patch_httpx_transport(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    real_async_client = httpx.AsyncClient

    def make_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    def make_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", make_client)
    monkeypatch.setattr(httpx, "AsyncClient", make_async_client)


def test_lazy_supports_none_factory_and_dunder_forwarding():
    calls = 0

    def make_none():
        nonlocal calls
        calls += 1
        return None

    lazy_none = Lazy(make_none)
    assert "uninitialized" in repr(lazy_none)
    assert bool(lazy_none) is False
    assert bool(lazy_none) is False
    assert calls == 1
    assert repr(lazy_none) == "None"

    lazy_fn = Lazy(lambda: (lambda x: x + 1))
    assert lazy_fn(41) == 42


def test_protocol_failure_never_fabricates_metrics():
    client = GoJudgeClient()
    with pytest.raises(ProtocolError):
        client._decode_results([], False)
    with pytest.raises(ProtocolError):
        client._decode_results([{"status": "Accepted"}], True)
    with pytest.raises(ProtocolError):
        client._parse_single_result({})
    result = client._parse_single_result({"status": "Runtime Error", "error": "failed"})
    assert result["time_ms"] is None and result["memory_kb"] is None
    assert result["stderr"] == "failed"


def test_gojudge_auth_headers_backward_and_forward_compatible(monkeypatch):
    seen_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"buildVersion": "1.0"})

    _patch_httpx_transport(monkeypatch, handler)
    monkeypatch.delenv("GO_JUDGE_AUTH_TOKEN", raising=False)

    GoJudgeClient(base_url="http://goj.local").get_version()
    assert "authorization" not in seen_headers[-1]

    monkeypatch.setenv("GO_JUDGE_AUTH_TOKEN", "env-secret")
    GoJudgeClient(base_url="http://goj.local").get_version()
    assert seen_headers[-1]["authorization"] == "Bearer env-secret"

    client = GoJudgeClient(
        base_url="http://goj.local",
        auth_token="explicit-secret",
        headers={"X-API-Key": "gw-key"},
    )
    client.get_version()
    assert seen_headers[-1]["authorization"] == "Bearer explicit-secret"
    assert seen_headers[-1]["x-api-key"] == "gw-key"


def test_gojudge_auth_failure_raises_authentication_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    _patch_httpx_transport(monkeypatch, handler)
    client = GoJudgeClient(base_url="http://goj.local", auth_token="bad-token")

    with pytest.raises(AuthenticationError, match="401"):
        client.get_version()

    with pytest.raises(AuthenticationError, match="401"):
        client.check_health()


@pytest.mark.asyncio
async def test_gojudge_file_endpoints_sync_and_async(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer file-token"
        if request.method == "GET" and request.url.path == "/file":
            return httpx.Response(200, json={"fid-1": "input.txt"})
        if request.method == "POST" and request.url.path == "/file":
            return httpx.Response(200, json="fid-1")
        if request.method == "GET" and request.url.path == "/file/fid-1":
            return httpx.Response(200, content=b"hello-file")
        if request.method == "DELETE" and request.url.path == "/file/fid-1":
            return httpx.Response(200)
        return httpx.Response(404)

    _patch_httpx_transport(monkeypatch, handler)
    client = GoJudgeClient(base_url="http://goj.local", auth_token="file-token")

    assert client.upload_file("input.txt", "hello-file") == "fid-1"
    assert client.list_files() == {"fid-1": "input.txt"}
    assert client.download_file("fid-1") == b"hello-file"
    client.delete_file("fid-1")

    assert await client.a_upload_file("input.txt", b"hello-file") == "fid-1"
    assert await client.a_list_files() == {"fid-1": "input.txt"}
    assert await client.a_download_file("fid-1") == b"hello-file"
    await client.a_delete_file("fid-1")


def test_run_code_compiles_caches_executes_and_cleans_up(monkeypatch):
    run_requests = []
    deleted_files = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/run":
            payload = json.loads(request.content)
            run_requests.append(payload)
            if len(run_requests) == 1:
                command = payload["cmd"][0]
                assert command["copyOutCached"] == ["solution"]
                assert command["procLimit"] > 0
                assert "copyOut" not in command
                return httpx.Response(
                    200,
                    json=[
                        {
                            "status": "Accepted",
                            "files": {"stdout": "", "stderr": ""},
                            "fileIds": {"solution": "compiled-id"},
                        }
                    ],
                )
            command = payload["cmd"][0]
            assert command["copyIn"] == {"solution": {"fileId": "compiled-id"}}
            return httpx.Response(
                200,
                json=[{"status": "Accepted", "files": {"stdout": "hello\n", "stderr": ""}}],
            )
        if request.method == "DELETE" and request.url.path == "/file/compiled-id":
            deleted_files.append("compiled-id")
            return httpx.Response(200)
        return httpx.Response(404)

    _patch_httpx_transport(monkeypatch, handler)
    result = GoJudgeClient(base_url="http://goj.local").run_code(
        '#include <stdio.h>\nint main(void) { puts("hello"); }', language="c"
    )

    assert result["status"] == "Accepted"
    assert result["stdout"] == "hello\n"
    assert len(run_requests) == 2
    assert deleted_files == ["compiled-id"]


@pytest.mark.asyncio
async def test_scheduler_metrics_and_priority_order():
    metrics = default_scheduler.get_metrics()
    assert metrics["max_concurrency"] >= 1

    strict_scheduler = TaskScheduler(max_concurrency=1)
    execution_order = []

    async def blocker():
        await asyncio.sleep(0.05)
        execution_order.append("blocker")

    async def batch_job():
        execution_order.append("batch")

    async def interactive_job():
        execution_order.append("interactive")

    t0 = asyncio.create_task(strict_scheduler.schedule(blocker, priority=TaskPriority.NORMAL))
    await asyncio.sleep(0.01)
    t_batch = asyncio.create_task(strict_scheduler.schedule(batch_job, priority=TaskPriority.BATCH))
    await asyncio.sleep(0.005)
    t_inter = asyncio.create_task(
        strict_scheduler.schedule(interactive_job, priority=TaskPriority.INTERACTIVE)
    )
    await asyncio.gather(t0, t_batch, t_inter)
    assert execution_order == ["blocker", "interactive", "batch"]
    await strict_scheduler.aclose()


@pytest.mark.asyncio
async def test_scheduler_raises_capacity_error_when_full():
    scheduler = TaskScheduler(max_concurrency=1, max_queue_size=1)
    gate = asyncio.Event()

    async def hold():
        await gate.wait()
        return "done"

    t1 = asyncio.create_task(scheduler.schedule(hold))
    await asyncio.sleep(0.01)
    t2 = asyncio.create_task(scheduler.schedule(hold))
    await asyncio.sleep(0.01)

    with pytest.raises(CapacityError):
        await scheduler.schedule(hold)

    gate.set()
    await asyncio.gather(t1, t2)
    await scheduler.aclose()
