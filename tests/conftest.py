"""共享 fixture：MockTransport 注入与全局单例重置。"""

import httpx
import pytest

import sandbox_goj
import sandbox_goj.goj as goj_module
import sandbox_goj.scheduler as scheduler_module
from sandbox_goj.goj import GoJudgeClient
from sandbox_goj.lazy import Lazy
from sandbox_goj.scheduler import _create_default_scheduler


@pytest.fixture
def patch_transport(monkeypatch):
    """返回 apply(handler)：把 handler 经 MockTransport 注入 httpx 客户端工厂。

    GoJudgeClient 延迟实例化底层 httpx.Client / AsyncClient 连接池，
    因此替换工厂即可让所有请求走内存模拟服务，无需真实网络。
    """

    def apply(handler):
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

    return apply


@pytest.fixture
def fresh_singletons(monkeypatch, tmp_path):
    """把 goj_client / default_scheduler 的全部绑定替换为全新 Lazy 实例，并隔离环境变量与租约目录."""
    for env_name in (
        "GO_JUDGE_AUTH_TOKEN",
        "GO_JUDGE_CONCURRENCY_LIMIT",
        "GO_JUDGE_MEMORY_BUDGET_MB",
        "GO_JUDGE_COMPILE_MEMORY_MB",
        "GO_JUDGE_CPP_OPT",
        "GO_JUDGE_SHARED_LIMITER",
        "GO_JUDGE_LIMITER_SCOPE",
        "GO_JUDGE_MAX_CONNECTIONS",
        "GO_JUDGE_MAX_KEEPALIVE_CONNECTIONS",
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("GO_JUDGE_LIMITER_DIR", str(tmp_path / "limiter"))

    new_scheduler = Lazy(_create_default_scheduler)
    new_client = Lazy(GoJudgeClient)
    monkeypatch.setattr(scheduler_module, "default_scheduler", new_scheduler)
    monkeypatch.setattr(goj_module, "default_scheduler", new_scheduler)
    monkeypatch.setattr(sandbox_goj, "default_scheduler", new_scheduler)
    monkeypatch.setattr(goj_module, "default_client", new_client)
    monkeypatch.setattr(sandbox_goj, "goj_client", new_client)
