"""sandbox-goj 沙箱客户端与调度器的异常体系。

所有自定义异常继承 SandboxError，并携带稳定的类属性 code 作为机器可读错误标识。
"""


class SandboxError(Exception):
    """所有沙箱客户端与调度器异常的基类。

    类属性 code 提供稳定的机器可读错误标识（"sandbox_error"）。
    """

    code = "sandbox_error"


class AuthenticationError(SandboxError):
    """服务拒绝认证时抛出（凭证无效或权限不足）。"""

    code = "authentication_error"


class ProtocolError(SandboxError):
    """服务返回的结果结构不符合预期时抛出（缺失状态、非法指标、空结果等）。"""

    code = "protocol_error"


class CapacityError(SandboxError):
    """调度器等待队列已满、无法接受新任务时抛出。"""

    code = "capacity_error"
