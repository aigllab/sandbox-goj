"""模块级便捷函数：与客户端方法的签名一致性与转发等价性。"""

import asyncio
import inspect

import fake_goj
import sandbox_goj
from sandbox_goj import GoJudgeClient, TaskPriority


def _client_signature(method):
    signature = inspect.signature(method)
    params = list(signature.parameters.values())[1:]  # 去掉 self
    return inspect.Signature(params, return_annotation=signature.return_annotation)


def test_wrapper_signatures_match_client():
    """便捷函数签名必须与客户端方法逐字一致（防止默认值/类型漂移）。"""
    for name in ("run_code", "a_run_code", "raw_run", "a_raw_run"):
        wrapper = getattr(sandbox_goj, name)
        method = getattr(GoJudgeClient, name)
        assert inspect.signature(wrapper) == _client_signature(method), name


def test_run_code_wrapper_forwards(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = sandbox_goj.run_code('print("Hello GoJudge")')
    assert result["status"] == "Accepted"
    assert result["stdout"] == "Hello GoJudge\n"


def test_a_run_code_wrapper_forwards(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    result = asyncio.run(
        sandbox_goj.a_run_code('print("Hello Async")', priority=TaskPriority.INTERACTIVE)
    )
    assert result["status"] == "Accepted"
    assert result["stdout"] == "Hello Async\n"


def test_raw_run_wrappers_forward(patch_transport, fresh_singletons):
    patch_transport(fake_goj.make_handler())
    payload = {"cmd": [{"args": ["/bin/echo", "hi"], "files": [{"content": ""}]}]}
    sync_results = sandbox_goj.raw_run(payload)
    async_results = asyncio.run(sandbox_goj.a_raw_run(payload))
    assert sync_results[0]["files"]["stdout"] == "hi\n"
    assert async_results[0]["files"]["stdout"] == "hi\n"
