"""Go Judge (go-judge) 沙箱服务客户端模块.

提供两个层级的能力:
1. 原生接口: raw_run / a_raw_run 直接提交执行请求字典, 以及文件缓存与服务信息方法
2. 高层封装: run_code / a_run_code 快速执行 Python / C / C++ 并清洗评测结果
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
            base_url: 服务基础地址，默认读取环境变量 GO_JUDGE_API_BASE，
                      未设置时使用 http://127.0.0.1:5050；末尾斜杠会被去除。
            timeout: 单次服务调用的超时秒数。
            scheduler: 并发任务调度器；默认使用全局懒加载单例 default_scheduler。
            auth_token: 可选认证令牌；未传时回退读取环境变量 GO_JUDGE_AUTH_TOKEN，
                        均未设置时不发送认证头（兼容无认证的内网部署）。
            headers: 附加请求头字段（如网关自定义鉴权头）。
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
    # 1. 服务信息接口
    # ----------------------------------------------------------------------
    def get_version(self) -> Dict[str, Any]:
        """获取沙箱服务的编译器与 Go 运行时版本信息.

        Returns:
            版本信息字典（如 buildVersion 等键，具体以服务版本为准）。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return self._request("GET", "/version").json()

    def get_config(self) -> Dict[str, Any]:
        """获取沙箱服务配置与支持的运行参数.

        Returns:
            服务配置字典（如并发上限、文件缓存保留时间等，具体以服务版本为准）。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return self._request("GET", "/config").json()

    def check_health(self) -> bool:
        """检查沙箱服务是否可连通.

        Returns:
            服务可达时返回 True；网络故障（不可达、超时等）时返回 False。

        Raises:
            AuthenticationError: 认证失败不视为网络不可达，直接抛出。
        """
        try:
            self.get_version()
            return True
        except AuthenticationError:
            raise
        except Exception:
            return False

    # ----------------------------------------------------------------------
    # 2. 文件缓存接口
    # ----------------------------------------------------------------------
    def list_files(self) -> Dict[str, str]:
        """列出沙箱文件缓存中已保存的文件.

        Returns:
            文件 ID 到文件名的映射字典。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return self._request("GET", "/file").json()

    async def a_list_files(self) -> Dict[str, str]:
        """异步列出沙箱文件缓存中已保存的文件.

        Returns:
            文件 ID 到文件名的映射字典。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return (await self._a_request("GET", "/file")).json()

    def upload_file(self, name: str, content: Union[bytes, str]) -> str:
        """将文件保存到沙箱文件缓存，返回可在后续执行中引用的文件 ID.

        Args:
            name: 文件名（含扩展名），用于列表展示。
            content: 文件内容；传入 str 时自动按 UTF-8 编码。

        Returns:
            文件 ID 字符串（fileId）。可传给 download_file / delete_file，
            或在 raw_run 入参字典的 copyIn 中以 {"fileId": ...} 引用。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        data = content.encode("utf-8") if isinstance(content, str) else content
        resp = self._request("POST", "/file", files={"file": (name, data)})
        return resp.json()

    async def a_upload_file(self, name: str, content: Union[bytes, str]) -> str:
        """异步将文件保存到沙箱文件缓存，返回可在后续执行中引用的文件 ID.

        Args:
            name: 文件名（含扩展名），用于列表展示。
            content: 文件内容；传入 str 时自动按 UTF-8 编码。

        Returns:
            文件 ID 字符串（fileId）。可传给 a_download_file / a_delete_file，
            或在 a_raw_run 入参字典的 copyIn 中以 {"fileId": ...} 引用。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        data = content.encode("utf-8") if isinstance(content, str) else content
        resp = await self._a_request("POST", "/file", files={"file": (name, data)})
        return resp.json()

    def download_file(self, file_id: str) -> bytes:
        """按文件 ID 读取沙箱缓存文件的原始内容.

        Args:
            file_id: upload_file 返回的文件 ID。

        Returns:
            文件内容字节串。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 文件不存在或服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return self._request("GET", f"/file/{file_id}").content

    async def a_download_file(self, file_id: str) -> bytes:
        """异步按文件 ID 读取沙箱缓存文件的原始内容.

        Args:
            file_id: a_upload_file 返回的文件 ID。

        Returns:
            文件内容字节串。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 文件不存在或服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return (await self._a_request("GET", f"/file/{file_id}")).content

    def delete_file(self, file_id: str) -> None:
        """按文件 ID 删除沙箱缓存文件，释放缓存空间.

        Args:
            file_id: upload_file 返回的文件 ID。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 文件不存在或服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        self._request("DELETE", f"/file/{file_id}")

    async def a_delete_file(self, file_id: str) -> None:
        """异步按文件 ID 删除沙箱缓存文件，释放缓存空间.

        Args:
            file_id: a_upload_file 返回的文件 ID。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 文件不存在或服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        await self._a_request("DELETE", f"/file/{file_id}")

    # ----------------------------------------------------------------------
    # 3. 原生执行接口
    # ----------------------------------------------------------------------
    def raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """按原样提交执行请求字典，在受限沙箱环境中执行程序.

        不做任何清洗或单位换算，适合需要完全控制执行参数的调用方。

        Args:
            request_payload: 执行请求字典，顶层键为 cmd（命令字典列表）。
                每个命令字典的键与取值见 docs/advanced.md 的入参字典 schema。

        Returns:
            原始结果字典列表，与 cmd 中的命令一一对应。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return self._request("POST", "/run", json=request_payload).json()

    async def a_raw_run(self, request_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """异步按原样提交执行请求字典（不经过调度器，适合自行控制并发的调用方）.

        Args:
            request_payload: 执行请求字典，顶层键为 cmd（命令字典列表）。
                每个命令字典的键与取值见 docs/advanced.md 的入参字典 schema。

        Returns:
            原始结果字典列表，与 cmd 中的命令一一对应。

        Raises:
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
        return (await self._a_request("POST", "/run", json=request_payload)).json()

    # ----------------------------------------------------------------------
    # 4. 高层执行封装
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
        """在沙箱中执行单段代码并返回清洗后的评测结果（同步，不经过调度器）.

        C / C++ 采用编译加执行两阶段流程；编译失败时结果 status 为
        "Compile Error"（SDK 合成状态），stderr 携带编译器输出。

        Args:
            code: 源代码文本。
            language: 语言，支持 python/python3/py、c、cpp/c++（不区分大小写）。
            stdin: 传给程序的标准输入文本。
            time_limit_ms: CPU 时间上限（毫秒），必须为正数。
            memory_limit_mb: 内存上限（MB），必须为正数。
            clock_limit_ms: 墙钟时间上限（毫秒）；默认取 time_limit_ms 的 3 倍。

        Returns:
            评测结果字典，键包括:
            status（评测状态）、stdout、stderr、exit_status、
            time_ms（毫秒，保留两位小数）、memory_kb（KB，保留两位小数）、
            raw_result（未清洗的原始结果字典）。

        Raises:
            ValueError: 语言不支持，或资源上限非正数。
            ProtocolError: 服务返回的结果结构不符合预期。
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """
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
        """异步执行单段代码并返回评测结果（经由调度器排队与限流）.

        与 run_code 的执行语义一致（含 C / C++ 两阶段编译执行），
        但任务会提交到 self.scheduler，按优先级排队并受并发上限约束。

        Args:
            code: 源代码文本。
            language: 语言，支持 python/python3/py、c、cpp/c++（不区分大小写）。
            stdin: 传给程序的标准输入文本。
            time_limit_ms: CPU 时间上限（毫秒），必须为正数。
            memory_limit_mb: 内存上限（MB），必须为正数。
            clock_limit_ms: 墙钟时间上限（毫秒）；默认取 time_limit_ms 的 3 倍。
            priority: 调度优先级，数值越小越优先，建议使用 TaskPriority。
            schedule_timeout: 排队加执行的总超时秒数；默认不限制。

        Returns:
            评测结果字典，键与 run_code 一致。

        Raises:
            ValueError: 语言不支持，或资源上限非正数。
            ProtocolError: 服务返回的结果结构不符合预期。
            CapacityError: 调度器等待队列已满。
            asyncio.TimeoutError: 超过 schedule_timeout 仍未完成。
            RuntimeError: 调度器已关闭。
            AuthenticationError: 服务拒绝认证（凭证无效或权限不足）。
            httpx.HTTPStatusError: 服务返回其他失败状态。
            httpx.HTTPError: 网络不可达或请求超时。
        """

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
