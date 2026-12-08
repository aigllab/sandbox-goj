"""供示例测试使用的内存版 Go Judge 服务模拟器（httpx.MockTransport handler）。

不是真实沙箱：按执行请求字典中的程序类型返回确定性结果，
并从源码的 print("...") / puts("...") 字面量提取输出文本，
使示例在模拟服务与真实服务下的输出一致。
"""

import json
import re

import httpx


def make_handler(*, auth_token=None):
    """构造有状态 handler。

    Args:
        auth_token: 不为 None 时，要求请求携带对应 Bearer 令牌，否则拒绝认证。
    """
    files = {}  # 文件 ID -> (文件名, 内容字节)
    counter = {"n": 0}

    def next_id(prefix):
        counter["n"] += 1
        return f"{prefix}-{counter['n']}"

    def result(stdout="", stderr="", status="Accepted"):
        return {
            "status": status,
            "exitStatus": 0,
            "time": 2_000_000,
            "memory": 2 * 1024 * 1024,
            "files": {"stdout": stdout, "stderr": stderr},
        }

    def run_command(cmd):
        args = cmd.get("args") or []
        program = args[0] if args else ""
        copy_in = cmd.get("copyIn") or {}
        if program in ("/usr/bin/gcc", "/usr/bin/g++"):
            src_name = "solution.cpp" if program.endswith("g++") else "solution.c"
            source = copy_in.get(src_name, {}).get("content", "")
            file_id = next_id("compiled")
            files[file_id] = ("solution", source.encode("utf-8"))
            compiled = result()
            compiled["fileIds"] = {"solution": file_id}
            return compiled
        if args == ["./solution"]:
            file_id = copy_in.get("solution", {}).get("fileId")
            source = files.get(file_id, ("", b""))[1].decode("utf-8")
            stdout = "".join(m + "\n" for m in re.findall(r'puts\("([^"]*)"\)', source))
            return result(stdout=stdout)
        if program == "/usr/bin/python3":
            code = copy_in.get("solution.py", {}).get("content", "")
            stdout = "".join(m + "\n" for m in re.findall(r'print\("([^"]*)"\)', code))
            return result(stdout=stdout)
        if program == "/bin/echo":
            return result(stdout=" ".join(args[1:]) + "\n")
        return result(status="Internal Error", stderr=f"unknown program: {program}")

    def parse_upload(request):
        content_type = request.headers.get("content-type", "")
        boundary = content_type.split("boundary=")[-1].encode("utf-8")
        for part in request.content.split(b"--" + boundary):
            if b"filename=" not in part:
                continue
            header_blob, _, body = part.partition(b"\r\n\r\n")
            match = re.search(rb'filename="([^"]*)"', header_blob)
            name = match.group(1).decode("utf-8") if match else "unnamed"
            if body.endswith(b"\r\n"):
                body = body[:-2]
            return name, body
        return "unnamed", b""

    def handler(request: httpx.Request) -> httpx.Response:
        if auth_token is not None:
            if request.headers.get("authorization") != f"Bearer {auth_token}":
                return httpx.Response(401, json={"error": "unauthorized"})
        method, path = request.method, request.url.path
        if path == "/version":
            return httpx.Response(200, json={"buildVersion": "fake-1.13.3"})
        if path == "/config":
            return httpx.Response(200, json={"parallelism": 8})
        if path == "/file" and method == "GET":
            return httpx.Response(200, json={fid: name for fid, (name, _) in files.items()})
        if path == "/file" and method == "POST":
            name, content = parse_upload(request)
            file_id = next_id("file")
            files[file_id] = (name, content)
            return httpx.Response(200, json=file_id)
        if path.startswith("/file/"):
            file_id = path[len("/file/"):]
            if method == "GET":
                if file_id not in files:
                    return httpx.Response(404, json={"error": "file not found"})
                return httpx.Response(200, content=files[file_id][1])
            if method == "DELETE":
                files.pop(file_id, None)
                return httpx.Response(200)
        if path == "/run" and method == "POST":
            payload = json.loads(request.content)
            return httpx.Response(200, json=[run_command(cmd) for cmd in payload["cmd"]])
        return httpx.Response(404, json={"error": "not found"})

    return handler
