#!/usr/bin/env python3
"""Smoke tests for the local go-judge deployment.

Usage:
    uv run --project .. python scripts/smoke-test.py
    uv run --project .. python scripts/smoke-test.py --base-url http://127.0.0.1:5050
    uv run --project .. python scripts/smoke-test.py --token "$GO_JUDGE_AUTH_TOKEN"
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gjrun import (  # noqa: E402
    BASE_ENV,
    PYTHON_ENV,
    GoJudgeClient,
    GoJudgeError,
    collector_files,
    compile_source,
    limits,
    run_prepared,
)

OUTPUT_LIMIT = 1024 * 1024
COMPILE_LIMITS = dict(memory_mb=512, cpu_time=10.0, wall_time=20.0, proc_limit=64)
RUN_LIMITS = dict(memory_mb=256, cpu_time=2.0, wall_time=5.0, proc_limit=32)


def command(args: list[str], stdin: str = "", env: list[str] | None = None, output_limit: int = OUTPUT_LIMIT, **limit_args: Any) -> dict[str, Any]:
    return {
        "args": args,
        "env": env or BASE_ENV,
        "files": collector_files(stdin, output_limit),
        **limits(**limit_args),
    }


def assert_status(result: dict[str, Any], expected: str) -> None:
    actual = result.get("status")
    if actual != expected:
        stderr = (result.get("files") or {}).get("stderr", "")
        raise AssertionError(
            f"status={actual!r}, expected {expected!r}, "
            f"error={result.get('error')!r}, stderr={stderr[:500]!r}"
        )


class Smoke:
    def __init__(self, strict: bool = False) -> None:
        self.passed = 0
        self.failed = 0
        self.strict = strict

    def check(self, name: str, fn: Callable[[], str | None]) -> None:
        try:
            detail = fn()
        except Exception as exc:  # noqa: BLE001 - report every failure
            self.failed += 1
            print(f"FAIL {name}: {exc}")
        else:
            self.passed += 1
            suffix = f": {detail}" if detail else ""
            print(f"PASS {name}{suffix}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test a go-judge deployment.")
    parser.add_argument("--base-url", default=os.environ.get("GO_JUDGE_API_BASE", "http://127.0.0.1:5050"))
    parser.add_argument("--token", default=os.environ.get("GO_JUDGE_AUTH_TOKEN", ""))
    parser.add_argument("--metrics-url", default="http://127.0.0.1:5052/metrics")
    parser.add_argument("--skip-metrics", action="store_true", help="skip the Prometheus metrics check")
    parser.add_argument("--strict", action="store_true", help="treat optional/version differences as failures")
    args = parser.parse_args(argv)

    client = GoJudgeClient(args.base_url, args.token)
    suite = Smoke(strict=args.strict)

    def check_version() -> str:
        data = client.version()
        build = data.get("buildVersion")
        if not build:
            raise AssertionError(f"missing buildVersion: {data}")
        expected_version = os.environ.get("GOJUDGE_VERSION")
        if args.strict and expected_version and build != expected_version:
            raise AssertionError(f"expected {expected_version}, got {build}")
        if expected_version and build != expected_version:
            print(f"WARN: configured {expected_version}, running {build}")
        platform = data.get("platform")
        if not platform:
            raise AssertionError(f"missing platform: {data}")
        return f"{build} ({data.get('os')}/{platform})"

    suite.check("version", check_version)

    def check_config() -> str:
        data = client.config()
        runner = data.get("runnerConfig") or {}
        cgroup_type = runner.get("cgroupType")
        clone3 = runner.get("clone3")
        store = data.get("fileStorePath")
        if cgroup_type != 2:
            message = f"cgroupType={cgroup_type!r}, expected 2: {data}"
            if args.strict:
                raise AssertionError(message)
            print(f"WARN: {message}")
        if clone3 is not True:
            message = f"clone3={clone3!r}, expected true: {data}"
            if args.strict:
                raise AssertionError(message)
            print(f"WARN: {message}")
        if not store:
            raise AssertionError(f"missing fileStorePath: {data}")
        return f"cgroupType={cgroup_type} clone3={clone3} fileStorePath={store}"

    suite.check("config/cgroup", check_config)

    def check_echo() -> str:
        result = client.run(command(["/bin/echo", "hello"], **RUN_LIMITS))
        assert_status(result, "Accepted")
        stdout = (result.get("files") or {}).get("stdout", "")
        if stdout != "hello\n":
            raise AssertionError(f"stdout={stdout!r}")
        return "stdout=hello"

    suite.check("direct-exec", check_echo)

    def check_c_compile_run() -> str:
        source = '#include <stdio.h>\nint main(){int a,b;if(scanf("%d %d",&a,&b)!=2)return 1;printf("%d",a+b);return 0;}\n'
        file_id, compile_result = compile_source(client, "c", source, **COMPILE_LIMITS)
        try:
            if not file_id:
                raise AssertionError(f"no fileId: {compile_result}")
            result = run_prepared(client, file_id, "2 3\n", language="c", **RUN_LIMITS)
            assert_status(result, "Accepted")
            stdout = (result.get("files") or {}).get("stdout", "")
            if stdout != "5":
                raise AssertionError(f"stdout={stdout!r}, expected '5'")
            return f"fileId={file_id}, stdout=5"
        finally:
            if file_id:
                client.delete_file(file_id)

    suite.check("c-compile-run", check_c_compile_run)

    def check_cpp_compile_run() -> str:
        source = '#include <iostream>\nint main(){std::cout<<"cpp-ok";}\n'
        file_id, compile_result = compile_source(client, "cpp", source, **COMPILE_LIMITS)
        try:
            if not file_id:
                raise AssertionError(f"no fileId: {compile_result}")
            result = run_prepared(client, file_id, "", language="cpp", **RUN_LIMITS)
            assert_status(result, "Accepted")
            stdout = (result.get("files") or {}).get("stdout", "")
            if stdout != "cpp-ok":
                raise AssertionError(f"stdout={stdout!r}, expected 'cpp-ok'")
            return f"fileId={file_id}, stdout=cpp-ok"
        finally:
            if file_id:
                client.delete_file(file_id)

    suite.check("cpp-compile-run", check_cpp_compile_run)

    def check_python() -> str:
        result = client.run(command(["/usr/bin/python3", "-c", "print(42)"], env=PYTHON_ENV, **RUN_LIMITS))
        assert_status(result, "Accepted")
        stdout = (result.get("files") or {}).get("stdout", "")
        if stdout != "42\n":
            raise AssertionError(f"stdout={stdout!r}")
        return "stdout=42"

    suite.check("python", check_python)

    def check_tle() -> str:
        result = client.run(command(
            ["/usr/bin/python3", "-c", "while True: pass"],
            env=PYTHON_ENV,
            memory_mb=128,
            cpu_time=1.0,
            wall_time=3.0,
            proc_limit=32,
        ))
        assert_status(result, "Time Limit Exceeded")
        return f"exit={result.get('exitStatus')} cpu={result.get('time', 0) / 1e9:.3f}s"

    suite.check("tle", check_tle)

    def check_mle() -> str:
        code = 'x=bytearray(200*1024*1024)\nprint("allocated")'
        result = client.run(command(
            ["/usr/bin/python3", "-c", code],
            env=PYTHON_ENV,
            memory_mb=64,
            cpu_time=3.0,
            wall_time=5.0,
            proc_limit=32,
        ))
        assert_status(result, "Memory Limit Exceeded")
        return f"memory={result.get('memory', 0) / 1024 / 1024:.1f}MiB"

    suite.check("mle", check_mle)

    def check_ole() -> str:
        code = 'print("x" * (5 * 1024 * 1024))'
        result = client.run(command(
            ["/usr/bin/python3", "-c", code],
            env=PYTHON_ENV,
            output_limit=1024 * 1024,
            memory_mb=128,
            cpu_time=3.0,
            wall_time=5.0,
            proc_limit=32,
        ))
        assert_status(result, "Output Limit Exceeded")
        return "stdout collector truncated"

    suite.check("ole", check_ole)

    def check_file_cache() -> str:
        source = '#include <stdio.h>\nint main(){puts("cache-ok");return 0;}\n'
        file_id, compile_result = compile_source(client, "c", source, **COMPILE_LIMITS)
        try:
            if not file_id:
                raise AssertionError(f"no fileId: {compile_result}")
            listing = client.request("/file")
            if not isinstance(listing, dict) or file_id not in listing:
                raise AssertionError(f"fileId {file_id} not in /file listing: {listing}")
            return f"fileId={file_id} present in /file"
        finally:
            if file_id:
                client.delete_file(file_id)

    suite.check("file-cache", check_file_cache)

    def check_concurrency() -> str:
        def one(index: int) -> str:
            result = client.run(command(["/bin/echo", f"job-{index}"], **RUN_LIMITS))
            assert_status(result, "Accepted")
            return (result.get("files") or {}).get("stdout", "").strip()

        with ThreadPoolExecutor(max_workers=8) as pool:
            outputs = list(pool.map(one, range(8)))
        expected = [f"job-{index}" for index in range(8)]
        if outputs != expected:
            raise AssertionError(f"outputs={outputs!r}")
        return "8 parallel runs accepted"

    suite.check("concurrency", check_concurrency)

    if not args.skip_metrics:
        def check_metrics() -> str:
            try:
                with urllib.request.urlopen(args.metrics_url, timeout=5) as response:
                    body = response.read().decode("utf-8", errors="replace")
            except (urllib.error.URLError, OSError) as exc:
                raise AssertionError(f"cannot read {args.metrics_url}: {exc}") from exc
            if "go_" not in body and "gin_" not in body:
                raise AssertionError("metrics response does not look like Prometheus output")
            return f"{len(body)} bytes from {args.metrics_url}"

        suite.check("metrics", check_metrics)

    print()
    print(f"SUMMARY: {suite.passed} passed, {suite.failed} failed")
    return 1 if suite.failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GoJudgeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
