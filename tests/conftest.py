"""共享 fixture：MockTransport 注入与全局单例重置。"""

import httpx
import pytest

import sandbox_goj
import sandbox_goj.goj as goj_module
import sandbox_goj.scheduler as scheduler_module
from sandbox_goj.goj import GoJudgeClient
from sandbox_goj.lazy import Lazy
from sandbox_goj.scheduler import TaskScheduler


@pytest.fixture
def patch_transport(monkeypatch):
    """返回 apply(handler)：把 handler 经 MockTransport 注入 httpx 客户端工厂。

    GoJudgeClient 每次调用都新建 httpx.Client / AsyncClient，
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
def fresh_singletons(monkeypatch):
    """把 goj_client / default_scheduler 的全部绑定替换为全新 Lazy 实例。

    default_scheduler 有三处绑定（scheduler 模块、goj 模块、包顶层），
    goj_client 有两处（goj 模块的 default_client、包顶层）。
    TaskScheduler 的队列会绑定首次使用它的事件循环；不重置的话，
    第二个 asyncio.run 的测试会报跨事件循环错误。
    """
    monkeypatch.delenv("GO_JUDGE_AUTH_TOKEN", raising=False)
    new_scheduler = Lazy(TaskScheduler)
    new_client = Lazy(GoJudgeClient)
    monkeypatch.setattr(scheduler_module, "default_scheduler", new_scheduler)
    monkeypatch.setattr(goj_module, "default_scheduler", new_scheduler)
    monkeypatch.setattr(sandbox_goj, "default_scheduler", new_scheduler)
    monkeypatch.setattr(goj_module, "default_client", new_client)
    monkeypatch.setattr(sandbox_goj, "goj_client", new_client)
