"""真实 Go Judge 服务下运行同一批示例（integration 标记，CI 默认排除）。

运行方式：先启动 go-judge-deploy 服务，再执行
GO_JUDGE_API_BASE=http://127.0.0.1:5050 uv run pytest -m integration
"""

import asyncio
import os

import pytest

from sandbox_goj import GoJudgeClient
from test_examples import _load_example

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def live_service():
    if not os.getenv("GO_JUDGE_API_BASE"):
        pytest.skip("GO_JUDGE_API_BASE 未设置，跳过真实服务示例测试")
    try:
        healthy = GoJudgeClient().check_health()
    except Exception as exc:
        pytest.skip(f"Go Judge 服务不可用: {exc}")
    if not healthy:
        pytest.skip("Go Judge 服务不可达")


def test_quickstart_sync_live():
    results = _load_example("quickstart_sync").main()
    assert results["python"]["stdout"] == "Hello GoJudge\n"
    assert results["c"]["stdout"] == "Hello from C\n"


def test_async_quickstart_live():
    result = asyncio.run(_load_example("async_quickstart").main())
    assert result["stdout"] == "Hello Async\n"


def test_async_priority_live():
    results = asyncio.run(_load_example("async_priority").main())
    assert results["interactive"]["status"] == "Accepted"
    assert results["batch"]["status"] == "Accepted"


def test_file_roundtrip_live():
    result = _load_example("file_roundtrip").main()
    assert result["content"] == b"10 20\n"
    assert result["file_id"] not in result["after_delete"]


def test_file_roundtrip_async_live():
    result = asyncio.run(_load_example("file_roundtrip_async").main())
    assert result["content"] == b"10 20\n"
    assert result["file_id"] not in result["after_delete"]


def test_raw_run_payload_live():
    results = _load_example("raw_run_payload").main()
    assert results["sync"][0]["files"]["stdout"] == "hello raw_run\n"


def test_service_info_live():
    result = _load_example("service_info").main()
    assert result["healthy"] is True


def test_error_handling_live():
    outcomes = _load_example("error_handling").main()
    assert outcomes["auth"] in ("raised", "not-triggered")
    assert outcomes["timeout"] == "raised"
