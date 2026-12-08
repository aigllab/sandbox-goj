"""Go Judge (go-judge) 沙箱 API 客户端模块.

提供两个层级的能力:
1. 底层原始 REST 映射: raw_run, get_version, get_config, list_files, upload_file, download_file, delete_file 等
2. 高层业务封装: run_code, a_run_code, 支持 Python, C, C++ 等快速测试与结果清洗
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Union
import httpx

from sandbox_goj.errors import AuthenticationError, ProtocolError
from sandbox_goj.lazy import Lazy
from sandbox_goj.scheduler import TaskPriority, TaskScheduler, default_scheduler


class GoJudgeClient:
    """Go Judge 沙箱服务客户端."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        scheduler: Optional[TaskScheduler] = None,
        auth_token: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        """初始化 Go Judge 客户端.

        Args:
            base_url: Go Judge 服务基础地址，默认读取 GO_JUDGE_API_BASE 或 http://127.0.0.1:5050
            timeout: HTTP 请求超时秒数
            scheduler: 并发感知任务调度器
            auth_token: 可选 Bearer Token；未传时回退读取 GO_JUDGE_AUTH_TOKEN，
                        均未设置时不发送认证头（兼容无认证集群内网部署）
            headers: 可选额外 HTTP 请求头（如网关自定义鉴权头）
        """
        self.base_url = (
            base_url or os.getenv("GO_JUDGE_API_BASE", "http://127.0.0.1:5050")
        ).rstrip("/")
        self.timeout = timeout
        self.scheduler = scheduler or default_scheduler
        token = auth_token if auth_token is not None else os.getenv("GO_JUDGE_AUTH_TOKEN")
        self.auth_token: Optional[str] = token or None
        self.headers: Dict[str, str] = dict(headers) if headers else {}

    def _build_headers(self) -> Optional[Dict[str, str]]:
        merged = dict(self.headers)
        if self.auth_token and not any(k.lower() == "authorization" for k in merged):
            merged["Authorization"] = f"Bearer {self.auth_token}"
        return merged or None

    @staticmethod
    def _raise_for_status(resp: httpx.Response, url: str) -> None:
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if resp.status_code in (401, 403):
                raise AuthenticationError(
                    f"Go Judge authentication failed ({resp.status_code}) for {url}"
                ) from exc
            raise

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self.base_url}{path}"
        headers = self._build_headers()
        if headers:
            extra = kwargs.pop("headers", None)
            if extra:
                headers = {**headers, **extra}
            kwargs["headers"] = headers
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.request(method, url, **kwargs)
            self._raise_for_status(resp, url)
            return resp

    async def _a_request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self.base_url}{path}"
        headers = self._build_headers()
        if headers:
            extra = kwargs.pop("headers", None)
            if extra:
                headers = {**headers, **extra}
            kwargs["headers"] = headers
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.request(method, url, **kwargs)
            self._raise_for_status(resp, url)
            return resp

    # ----------------------------------------------------------------------
    # 1. 基础管理与信息接口 (底层映射)
    # ----------------------------------------------------------------------
    def get_version(self) -> Dict[str, Any]:
        """获取沙箱编译与 Go 运行时版本 (/version)."""
        return self._request("GET", "/version").json()

    def get_config(self) -> Dict[str, Any]:
        """获取沙箱配置与支持的运行参数 (/config)."""
        return self._request("GET", "/config").json()

    def check_health(self) -> bool:
        """检查 Go Judge 服务是否可连通（认证失败不视为网络不可达，直接抛出）."""
        try:
            self.get_version()
            return True
        except AuthenticationError:
            raise
        except Exception:
            return False

    # ----------------------------------------------------------------------
    # 2. 文件管理接口 (底层映射 /file)
    # ----------------------------------------------------------------------
    def list_files(self) -> Dict[str, str]:
        """列出沙箱已缓存的文件 ID 与文件名映射 (GET /file)."""
        return self._request("GET", "/file").json()

    async def a_list_files(self) -> Dict[str, str]:
        """异步列出沙箱已缓存的文件 ID 与文件名映射 (GET /file)."""
        return (await self._a_request("GET", "/file")).json()

    def upload_file(self, name: str, content: Union[bytes, str]) -> str:
        """上传文件到沙箱存储并返回 fileId (POST /file)."""
        data = content.encode("utf-8") if isinstance(content, str) else content
        resp = self._request("POST", "/file", files={"file": (name, data)})
        return resp.json()

    async def a_upload_file(self, name: str, content: Union[bytes, str]) -> str:
        """异步上传文件到沙箱存储并返回 fileId (POST /file)."""
        data = content.encode("utf-8") if isinstance(content, str) else content
        resp = await self._a_request("POST", "/file", files={"file": (name, data)})
        return resp.json()

    def download_file(self, file_id: str) -> bytes:
        """根据 fileId 下载沙箱缓存文件内容 (GET /file/:fileId)."""
        return self._request("GET", f"/file/{file_id}").content

    async def a_download_file(self, file_id: str) -> bytes:
        """异步根据 fileId 下载沙箱缓存文件内容 (GET /file/:fileId)."""
        return (await self._a_request("GET", f"/file/{file_id}")).content

    def delete_file(self, file_id: str) -> None:
        """根据 fileId 删除沙箱缓存文件 (DELETE /file/:fileId)."""
        self._request("DELETE", f"/file/{file_id}")

    async def a_delete_file(self, file_id: str) -> None:
        """异步根据 fileId 删除沙箱缓存文件 (DELETE /file/:fileId)."""
        await self._a_request("DELETE", f"/file/{file_id}")

    # ----------------------------------------------------------------------
    # 3. 原生沙箱任务执行 (底层直接映射 /run)
    # ----------------------------------------------------------------------
    def raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """调用原生 /run 接口在受限制沙箱环境中执行程序."""
        return self._request("POST", "/run", json=request_payload).json()

    async def a_raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """异步调用原生 /run 接口 (用于异步 Agent 或 Web 网关)."""
        return (await self._a_request("POST", "/run", json=request_payload)).json()

    # ----------------------------------------------------------------------
    # 4. 高层业务封装
    # ----------------------------------------------------------------------
    def run_code(
        self,
        code: str,
        language: str = "python",
        stdin: str = "",
        time_limit_ms: int = 2000,
        memory_limit_mb: int = 128,
        clock_limit_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """在 Go Judge 沙箱中执行单段代码并返回清洗后的评测结果."""
        payload, compiled = self._prepare_execution(
            code, language, stdin, time_limit_ms, memory_limit_mb, clock_limit_ms
        )
        if not compiled:
            return self._decode_results(self.raw_run(payload), False)
        return self._run_compiled_code(payload)

    async def a_run_code(
        self,
        code: str,
        language: str = "python",
        stdin: str = "",
        time_limit_ms: int = 2000,
        memory_limit_mb: int = 128,
        clock_limit_ms: Optional[int] = None,
        priority: int = TaskPriority.NORMAL,
        schedule_timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """异步执行单段代码并返回评测结果 (经由并发感知调度器进行排队与限流)."""

        async def _core_run() -> Dict[str, Any]:
            payload, compiled = self._prepare_execution(
                code, language, stdin, time_limit_ms, memory_limit_mb, clock_limit_ms
            )
            if not compiled:
                return self._decode_results(await self.a_raw_run(payload), False)
            return await self._a_run_compiled_code(payload)

        return await self.scheduler.schedule(
            func=_core_run,
            priority=priority,
            timeout=schedule_timeout,
        )

    # ----------------------------------------------------------------------
    # 内部辅助方法
    # ----------------------------------------------------------------------
    def _run_compiled_code(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        compile_results = self.raw_run({"cmd": [self._compile_command(payload)]})
        compile_result, file_id = self._validate_compile_result(compile_results)
        if file_id is None:
            return self._decode_results([compile_result], True)

        try:
            run_results = self.raw_run({"cmd": [self._run_command(payload, file_id)]})
            if not isinstance(run_results, list) or len(run_results) != 1:
                raise ProtocolError("Sandbox returned an invalid execution result")
            return self._decode_results([compile_result, run_results[0]], True)
        finally:
            self.delete_file(file_id)

    async def _a_run_compiled_code(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        compile_results = await self.a_raw_run({"cmd": [self._compile_command(payload)]})
        compile_result, file_id = self._validate_compile_result(compile_results)
        if file_id is None:
            return self._decode_results([compile_result], True)

        try:
            run_results = await self.a_raw_run({"cmd": [self._run_command(payload, file_id)]})
            if not isinstance(run_results, list) or len(run_results) != 1:
                raise ProtocolError("Sandbox returned an invalid execution result")
            return self._decode_results([compile_result, run_results[0]], True)
        finally:
            await self.a_delete_file(file_id)

    @staticmethod
    def _compile_command(payload: Dict[str, Any]) -> Dict[str, Any]:
        commands = payload.get("cmd")
        if not isinstance(commands, list) or len(commands) != 2:
            raise ProtocolError("Compiled execution requires compile and run commands")
        compile_command = dict(commands[0])
        compile_command.pop("copyOut", None)
        compile_command["copyOutCached"] = ["solution"]
        return compile_command

    @staticmethod
    def _run_command(payload: Dict[str, Any], file_id: str) -> Dict[str, Any]:
        commands = payload.get("cmd")
        if not isinstance(commands, list) or len(commands) != 2:
            raise ProtocolError("Compiled execution requires compile and run commands")
        run_command = dict(commands[1])
        run_command["copyIn"] = {"solution": {"fileId": file_id}}
        return run_command

    def _validate_compile_result(self, results: Any) -> tuple[Dict[str, Any], Optional[str]]:
        if not isinstance(results, list) or len(results) != 1:
            raise ProtocolError("Sandbox returned an invalid compilation result")
        compile_result = self._parse_single_result(results[0])
        if compile_result["status"] != "Accepted":
            return results[0], None
        file_ids = results[0].get("fileIds")
        file_id = file_ids.get("solution") if isinstance(file_ids, dict) else None
        if not isinstance(file_id, str) or not file_id:
            raise ProtocolError("Compilation did not return a cached executable")
        return results[0], file_id
    @staticmethod
    def _parse_single_result(res: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(res, dict) or not isinstance(res.get("status"), str) or not res["status"]:
            raise ProtocolError("Sandbox response requires a nonempty status")
        files = res.get("files", {})
        if not isinstance(files, dict):
            raise ProtocolError("Sandbox files must be an object")

        def metric(name, scale):
            value = res.get(name)
            if value is None:
                return None
            if not isinstance(value, (int, float)) or value < 0:
                raise ProtocolError(f"Invalid sandbox metric {name}: {value}")
            return round(value / scale, 2)

        return {
            "status": res["status"],
            "stdout": files.get("stdout", ""),
            "stderr": files.get("stderr", "") or res.get("error", ""),
            "exit_status": res.get("exitStatus"),
            "time_ms": metric("time", 1_000_000),
            "memory_kb": metric("memory", 1024),
            "raw_result": res,
        }

    def _prepare_execution(
        self, code, language, stdin, time_limit_ms, memory_limit_mb, clock_limit_ms
    ):
        if (
            time_limit_ms <= 0
            or memory_limit_mb <= 0
            or (clock_limit_ms is not None and clock_limit_ms <= 0)
        ):
            raise ValueError("Sandbox resource limits must be positive")
        lang = language.lower()
        limits = dict(
            code=code,
            stdin=stdin,
            cpu_limit=int(time_limit_ms * 1_000_000),
            clock_limit=int((clock_limit_ms or time_limit_ms * 3) * 1_000_000),
            memory_limit=int(memory_limit_mb * 1024 * 1024),
        )
        if lang in ("python", "python3", "py"):
            return self._build_python_payload(**limits), False
        if lang in ("c", "cpp", "c++"):
            return self._build_cpp_payload(**limits, is_cpp=lang != "c"), True
        raise ValueError(f"Unsupported sandbox language: {language}")

    def _decode_results(self, results, compiled):
        if not isinstance(results, list) or not results:
            raise ProtocolError("No execution results returned from sandbox")
        first = self._parse_single_result(results[0])
        if not compiled:
            return first
        if first["status"] != "Accepted":
            first["status"] = "Compile Error"
            return first
        if len(results) < 2:
            raise ProtocolError("Sandbox returned compilation success without execution result")
        return self._parse_single_result(results[1])

    @staticmethod
    def _build_python_payload(
        code: str,
        stdin: str,
        cpu_limit: int,
        clock_limit: int,
        memory_limit: int,
    ) -> Dict[str, Any]:
        return {
            "cmd": [
                {
                    "args": ["/usr/bin/python3", "solution.py"],
                    "env": ["PATH=/usr/bin:/bin", "PYTHONIOENCODING=utf-8"],
                    "files": [
                        {"content": stdin},
                        {"name": "stdout", "max": 1024 * 1024},
                        {"name": "stderr", "max": 1024 * 1024},
                    ],
                    "cpuLimit": cpu_limit,
                    "clockLimit": clock_limit,
                    "memoryLimit": memory_limit,
                    "procLimit": 30,
                    "copyIn": {"solution.py": {"content": code}},
                }
            ]
        }

    @staticmethod
    def _build_cpp_payload(
        code: str,
        stdin: str,
        is_cpp: bool,
        cpu_limit: int,
        clock_limit: int,
        memory_limit: int,
    ) -> Dict[str, Any]:
        compiler = "/usr/bin/g++" if is_cpp else "/usr/bin/gcc"
        src_name = "solution.cpp" if is_cpp else "solution.c"
        compile_args = (
            [compiler, "-O2", src_name, "-o", "solution"]
            if not is_cpp
            else [compiler, "-O3", "-std=c++17", src_name, "-o", "solution"]
        )

        return {
            "cmd": [
                {
                    "args": compile_args,
                    "env": ["PATH=/usr/bin:/bin"],
                    "files": [
                        {"content": ""},
                        {"name": "stdout", "max": 1024 * 1024},
                        {"name": "stderr", "max": 1024 * 1024},
                    ],
                    "cpuLimit": 10_000_000_000,
                    "clockLimit": 20_000_000_000,
                    "memoryLimit": 512 * 1024 * 1024,
                    "procLimit": 64,
                    "copyIn": {src_name: {"content": code}},
                    "copyOut": ["solution"],
                },
                {
                    "args": ["./solution"],
                    "env": ["PATH=/usr/bin:/bin"],
                    "files": [
                        {"content": stdin},
                        {"name": "stdout", "max": 1024 * 1024},
                        {"name": "stderr", "max": 1024 * 1024},
                    ],
                    "cpuLimit": cpu_limit,
                    "clockLimit": clock_limit,
                    "memoryLimit": memory_limit,
                    "procLimit": 20,
                    "copyIn": {
                        "solution": {"prepared": "solution"}
                    },
                },
            ]
        }


default_client = Lazy(GoJudgeClient)
