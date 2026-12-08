#!/usr/bin/env python3
"""Agent-friendly CLI and minimal go-judge client.

Examples:
    python3 scripts/gjrun.py --args /bin/echo hello
    python3 scripts/gjrun.py --lang c --source main.c --stdin input.txt
    python3 scripts/gjrun.py --lang python --code 'print(42)'
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import httpx

from sandbox_goj import AuthenticationError, GoJudgeClient as SandboxGoJudgeClient

DEFAULT_BASE_URL = os.environ.get("GO_JUDGE_API_BASE", "http://127.0.0.1:5050")
DEFAULT_TOKEN = os.environ.get("GO_JUDGE_AUTH_TOKEN", "")
BASE_ENV = ["PATH=/usr/bin:/bin", "LANG=C.UTF-8"]
PYTHON_ENV = BASE_ENV + ["PYTHONIOENCODING=utf-8"]

LANGUAGES: dict[str, dict[str, Any]] = {
    "c": {
        "source": "main.c",
        "compile": ["/usr/bin/gcc", "main.c", "-O2", "-std=c17", "-o", "main"],
        "output": "main",
        "run": ["main"],
        "env": BASE_ENV,
    },
    "cpp": {
        "source": "main.cpp",
        "compile": ["/usr/bin/g++", "main.cpp", "-O2", "-std=c++20", "-o", "main"],
        "output": "main",
        "run": ["main"],
        "env": BASE_ENV,
    },
    "python": {
        "source": "main.py",
        "compile": None,
        "output": None,
        "run": ["/usr/bin/python3", "main.py"],
        "env": PYTHON_ENV,
    },
}


class GoJudgeError(RuntimeError):
    """Raised when the go-judge service returns an error or is unreachable."""


class GoJudgeClient(SandboxGoJudgeClient):
    """Compatibility helper for the deployment CLI and smoke tests."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str = DEFAULT_TOKEN,
        timeout: float = 65.0,
    ) -> None:
        super().__init__(base_url=base_url, timeout=timeout, auth_token=token or None)

    def request(self, path: str, payload: Any = None, method: str | None = None) -> Any:
        request_method = method or ("POST" if payload is not None else "GET")
        try:
            response = self._request(
                request_method,
                path,
                **({"json": payload} if payload is not None else {}),
            )
            if not response.content:
                return None
            return response.json()
        except (AuthenticationError, httpx.HTTPError, json.JSONDecodeError) as exc:
            raise GoJudgeError(f"{request_method} {path} failed: {exc}") from exc

    def run(self, command: dict[str, Any]) -> dict[str, Any]:
        try:
            result = self.raw_run({"cmd": [command]})
        except (AuthenticationError, httpx.HTTPError) as exc:
            raise GoJudgeError(f"POST /run failed: {exc}") from exc
        if not isinstance(result, list) or len(result) != 1:
            raise GoJudgeError(f"unexpected /run response: {result!r}")
        return result[0]

    def delete_file(self, file_id: str) -> None:
        try:
            super().delete_file(file_id)
        except (AuthenticationError, httpx.HTTPError) as exc:
            raise GoJudgeError(f"DELETE /file/{file_id} failed: {exc}") from exc

    def version(self) -> dict[str, Any]:
        try:
            return self.get_version()
        except (AuthenticationError, httpx.HTTPError) as exc:
            raise GoJudgeError(f"GET /version failed: {exc}") from exc

    def config(self) -> dict[str, Any]:
        try:
            return self.get_config()
        except (AuthenticationError, httpx.HTTPError) as exc:
            raise GoJudgeError(f"GET /config failed: {exc}") from exc


def collector_files(stdin: str = "", output_limit: int = 1024 * 1024) -> list[dict[str, Any]]:
    return [
        {"content": stdin},
        {"name": "stdout", "max": output_limit},
        {"name": "stderr", "max": output_limit},
    ]


def limits(*, memory_mb: int, cpu_time: float, wall_time: float, proc_limit: int = 32) -> dict[str, int]:
    return {
        "memoryLimit": int(memory_mb * 1024 * 1024),
        "cpuLimit": int(cpu_time * 1_000_000_000),
        "clockLimit": int(wall_time * 1_000_000_000),
        "procLimit": proc_limit,
    }


def compile_source(
    client: GoJudgeClient,
    language: str,
    source: str,
    *,
    memory_mb: int = 512,
    cpu_time: float = 10.0,
    wall_time: float = 20.0,
    output_limit: int = 1024 * 1024,
    proc_limit: int = 64,
) -> tuple[str | None, dict[str, Any] | None]:
    spec = LANGUAGES[language]
    if spec["compile"] is None:
        return None, None
    result = client.run({
        "args": spec["compile"],
        "env": spec["env"],
        "files": collector_files("", output_limit),
        **limits(memory_mb=memory_mb, cpu_time=cpu_time, wall_time=wall_time, proc_limit=proc_limit),
        "copyIn": {spec["source"]: {"content": source}},
        "copyOutCached": [spec["output"]],
    })
    file_id = (result.get("fileIds") or {}).get(spec["output"])
    return file_id, result


def run_prepared(
    client: GoJudgeClient,
    file_id: str,
    stdin: str = "",
    *,
    language: str = "c",
    memory_mb: int = 256,
    cpu_time: float = 2.0,
    wall_time: float = 5.0,
    output_limit: int = 1024 * 1024,
    proc_limit: int = 32,
) -> dict[str, Any]:
    spec = LANGUAGES[language]
    return client.run({
        "args": spec["run"],
        "env": spec["env"],
        "files": collector_files(stdin, output_limit),
        **limits(memory_mb=memory_mb, cpu_time=cpu_time, wall_time=wall_time, proc_limit=proc_limit),
        "copyIn": {spec["output"]: {"fileId": file_id}},
    })


def run_source(
    client: GoJudgeClient,
    language: str,
    source: str,
    stdin: str = "",
    *,
    memory_mb: int = 256,
    cpu_time: float = 2.0,
    wall_time: float = 5.0,
    output_limit: int = 1024 * 1024,
) -> dict[str, Any]:
    spec = LANGUAGES[language]
    file_id: str | None = None
    compile_result: dict[str, Any] | None = None
    try:
        if spec["compile"] is not None:
            file_id, compile_result = compile_source(
                client,
                language,
                source,
                memory_mb=max(memory_mb, 512),
                cpu_time=max(cpu_time, 10.0),
                wall_time=max(wall_time, 20.0),
                output_limit=output_limit,
            )
            if compile_result is None or compile_result.get("status") != "Accepted" or not file_id:
                status = (compile_result or {}).get("status", "Internal Error")
                if status == "Accepted":
                    status = "Internal Error"
                return {
                    "phase": "compile",
                    "status": status,
                    "compile": compile_result,
                    "result": compile_result,
                }
            result = run_prepared(
                client,
                file_id,
                stdin,
                language=language,
                memory_mb=memory_mb,
                cpu_time=cpu_time,
                wall_time=wall_time,
                output_limit=output_limit,
            )
        else:
            result = client.run({
                "args": spec["run"],
                "env": spec["env"],
                "files": collector_files(stdin, output_limit),
                **limits(memory_mb=memory_mb, cpu_time=cpu_time, wall_time=wall_time),
                "copyIn": {spec["source"]: {"content": source}},
            })
        return {"phase": "run", "status": result.get("status"), "compile": compile_result, "result": result}
    finally:
        if file_id:
            try:
                client.delete_file(file_id)
            except GoJudgeError as exc:
                print(f"warning: failed to delete cached file {file_id}: {exc}", file=sys.stderr)


def read_stdin(path: str | None) -> str:
    if path:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def emit_result(result: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        run_result = result.get("result") or {}
        if result.get("status") != "Accepted" or run_result.get("status") != "Accepted":
            return 1
        return int(run_result.get("exitStatus") or 0)

    compile_result = result.get("compile")
    if compile_result:
        status = compile_result.get("status")
        print(f"compile: {status}", file=sys.stderr)
        stderr = (compile_result.get("files") or {}).get("stderr", "")
        if stderr:
            sys.stderr.write(stderr)
            if not stderr.endswith("\n"):
                sys.stderr.write("\n")
        if status != "Accepted":
            return 1

    run_result = result.get("result") or {}
    stdout = (run_result.get("files") or {}).get("stdout", "")
    stderr = (run_result.get("files") or {}).get("stderr", "")
    sys.stdout.write(stdout)
    sys.stderr.write(stderr)
    status = run_result.get("status", "Unknown")
    print(
        f"status: {status}  exit: {run_result.get('exitStatus')}  "
        f"cpu: {run_result.get('time', 0) / 1e9:.3f}s  "
        f"wall: {run_result.get('runTime', 0) / 1e9:.3f}s  "
        f"memory: {run_result.get('memory', 0) / 1024:.1f}KiB",
        file=sys.stderr,
    )
    if status != "Accepted":
        return 1
    return int(run_result.get("exitStatus") or 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a command or C/C++/Python source through go-judge.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="go-judge base URL (default: env GO_JUDGE_API_BASE or http://127.0.0.1:5050)")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="Bearer token (default: env GO_JUDGE_AUTH_TOKEN)")
    parser.add_argument("--lang", choices=sorted(LANGUAGES), help="source language")
    parser.add_argument("--source", help="source file path")
    parser.add_argument("--code", help="source code string")
    parser.add_argument("--stdin", dest="stdin_path", help="stdin file path")
    parser.add_argument("--memory-mb", type=int, default=256, help="run memory limit in MiB (default: 256)")
    parser.add_argument("--cpu-time", type=float, default=2.0, help="CPU time limit in seconds (default: 2)")
    parser.add_argument("--wall-time", type=float, default=5.0, help="wall clock limit in seconds (default: 5)")
    parser.add_argument("--output-limit", type=int, default=1024 * 1024, help="stdout/stderr collector limit in bytes (default: 1 MiB)")
    parser.add_argument("--json", action="store_true", help="print the raw JSON result")
    parser.add_argument("--args", nargs=argparse.REMAINDER, help="command to run (must be last), e.g. --args /bin/echo hello")
    args = parser.parse_args(argv)

    if args.args is not None:
        if args.lang or args.source or args.code:
            parser.error("--args cannot be combined with --lang/--source/--code")
        command = list(args.args)
        if command and command[0] == "--":
            command = command[1:]
        if not command:
            parser.error("--args requires a command")
        client = GoJudgeClient(args.base_url, args.token)
        stdin = read_stdin(args.stdin_path)
        result = client.run({
            "args": command,
            "env": BASE_ENV,
            "files": collector_files(stdin, args.output_limit),
            **limits(memory_mb=args.memory_mb, cpu_time=args.cpu_time, wall_time=args.wall_time),
        })
        return emit_result({"phase": "run", "status": result.get("status"), "compile": None, "result": result}, args.json)

    if not args.lang:
        parser.error("either --args or --lang is required")
    if args.source and args.code:
        parser.error("--source and --code are mutually exclusive")
    if args.source:
        try:
            with open(args.source, "r", encoding="utf-8") as handle:
                source = handle.read()
        except OSError as exc:
            parser.error(f"cannot read --source: {exc}")
    elif args.code is not None:
        source = args.code
    else:
        parser.error("--lang requires --source or --code")

    client = GoJudgeClient(args.base_url, args.token)
    stdin = read_stdin(args.stdin_path)
    result = run_source(
        client,
        args.lang,
        source,
        stdin,
        memory_mb=args.memory_mb,
        cpu_time=args.cpu_time,
        wall_time=args.wall_time,
        output_limit=args.output_limit,
    )
    return emit_result(result, args.json)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GoJudgeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
