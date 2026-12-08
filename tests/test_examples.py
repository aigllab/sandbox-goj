"""在 MockTransport 下运行 examples/ 的完整示例，验证文档示例闭环。"""

import asyncio
import importlib.util
from pathlib import Path

import fake_goj

ROOT = Path(__file__).resolve().parents[1]


def _load_example(name):
    path = ROOT / "examples" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"example_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_quickstart_sync(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    results = _load_example("quickstart_sync").main()
    assert results["python"]["status"] == "Accepted"
    assert results["python"]["stdout"] == "Hello GoJudge\n"
    assert results["c"]["status"] == "Accepted"
    assert results["c"]["stdout"] == "Hello from C\n"


def test_async_quickstart(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = asyncio.run(_load_example("async_quickstart").main())
    assert result["status"] == "Accepted"
    assert result["stdout"] == "Hello Async\n"


def test_async_priority(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    results = asyncio.run(_load_example("async_priority").main())
    assert results["interactive"]["stdout"] == "interactive\n"
    assert results["batch"]["stdout"] == "batch\n"
    assert results["metrics"]["max_concurrency"] == 2
    assert results["metrics"]["in_flight"] == 0
    assert results["metrics"]["queued"] == 0


def test_file_roundtrip(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = _load_example("file_roundtrip").main()
    assert result["content"] == b"10 20\n"
    assert result["file_id"] not in result["after_delete"]


def test_file_roundtrip_async(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = asyncio.run(_load_example("file_roundtrip_async").main())
    assert result["content"] == b"10 20\n"
    assert result["file_id"] not in result["after_delete"]


def test_raw_run_payload(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    results = _load_example("raw_run_payload").main()
    assert results["sync"][0]["files"]["stdout"] == "hello raw_run\n"
    assert results["async"][0]["status"] == "Accepted"


def test_service_info(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = _load_example("service_info").main()
    assert result["healthy"] is True
    assert "buildVersion" in result["version"]


def test_error_handling(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler(auth_token="server-secret"))
    outcomes = _load_example("error_handling").main()
    assert "ruby" in outcomes["value_error"]
    assert "capacity" in outcomes
    assert outcomes["timeout"] == "raised"
    assert outcomes["auth"] == "raised"
