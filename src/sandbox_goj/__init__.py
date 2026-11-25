"""Standalone Go Judge sandbox client and priority-aware async scheduler."""

from sandbox_goj.errors import AuthenticationError, CapacityError, ProtocolError, SandboxError
from sandbox_goj.goj import GoJudgeClient, default_client as goj_client
from sandbox_goj.lazy import Lazy
from sandbox_goj.scheduler import TaskPriority, TaskScheduler, default_scheduler


def run_code(*args, **kwargs):
    return goj_client.run_code(*args, **kwargs)


async def a_run_code(*args, **kwargs):
    return await goj_client.a_run_code(*args, **kwargs)


def raw_run(*args, **kwargs):
    return goj_client.raw_run(*args, **kwargs)


async def a_raw_run(*args, **kwargs):
    return await goj_client.a_raw_run(*args, **kwargs)


__all__ = [
    "AuthenticationError",
    "CapacityError",
    "GoJudgeClient",
    "Lazy",
    "ProtocolError",
    "SandboxError",
    "TaskPriority",
    "TaskScheduler",
    "a_raw_run",
    "a_run_code",
    "default_scheduler",
    "goj_client",
    "main",
    "raw_run",
    "run_code",
]


def main() -> None:
    """Print Go Judge connection diagnostics."""
    print("sandbox_goj module is running.")
    print(f"Go Judge API Base: {goj_client.base_url}")
    print(f"Scheduler Config: max_concurrency={default_scheduler.max_concurrency}")
    print("Checking Go Judge connection...")
    try:
        version_info = goj_client.get_version()
        print(f"[SUCCESS] Connected to Go Judge: {version_info}")
    except Exception as exc:
        print(f"[INFO] Go Judge is not reachable currently ({exc}).")
        print("Please ensure the Go Judge server is running locally (e.g., at port 5050).")


if __name__ == "__main__":
    main()
