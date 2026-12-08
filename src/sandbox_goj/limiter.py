"""硬件资源探测与单机多进程共享限制器 (CrossProcessLimiter).

提供两项核心能力:
1. 宿主机与容器 cgroup CPU/内存探测，以及面向 2C2G+ 服务器的自适应默认参数推导
2. 基于 POSIX `fcntl.flock` 的零外部依赖跨进程租约协调器:
   - 支持并发槽位 (max_concurrency) 与内存预算 (max_memory_mb) 双维度准入
   - 支持优先级排队感知 (INTERACTIVE > NORMAL > BATCH)
   - 进程异常崩溃 (含 SIGKILL) 后由内核自动释放文件锁，其余 Worker 即刻回收僵尸租约
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from sandbox_goj.errors import CapacityError

try:
    import fcntl

    POSIX_FLOCK_AVAILABLE = hasattr(fcntl, "flock")
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
    POSIX_FLOCK_AVAILABLE = False

_SAFE_SCOPE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def detect_cpu_count() -> int:
    """探测当前进程可用的 CPU 核心数（兼容容器 cgroup v2/v1 CPU 配额）."""
    os_cpus = os.cpu_count() or 2

    # cgroup v2: /sys/fs/cgroup/cpu.max -> "<quota> <period>"
    cpu_max = _read_text(Path("/sys/fs/cgroup/cpu.max"))
    if cpu_max:
        parts = cpu_max.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                quota = int(parts[0])
                period = int(parts[1])
                if quota > 0 and period > 0:
                    return max(1, min(os_cpus, math.ceil(quota / period)))
            except ValueError:
                pass

    # cgroup v1: cpu.cfs_quota_us / cpu.cfs_period_us
    quota_raw = _read_text(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
    period_raw = _read_text(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    if quota_raw and period_raw:
        try:
            quota = int(quota_raw)
            period = int(period_raw)
            if quota > 0 and period > 0:
                return max(1, min(os_cpus, math.ceil(quota / period)))
        except ValueError:
            pass

    return max(1, os_cpus)


def _detect_host_memory_mb() -> int:
    meminfo = _read_text(Path("/proc/meminfo"))
    if meminfo:
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        kb = int(parts[1])
                        if kb > 0:
                            return max(256, kb // 1024)
                    except ValueError:
                        pass

    if hasattr(os, "sysconf"):
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            phys_pages = os.sysconf("SC_PHYS_PAGES")
            if isinstance(page_size, int) and isinstance(phys_pages, int) and page_size > 0 and phys_pages > 0:
                return max(256, (page_size * phys_pages) // (1024 * 1024))
        except (ValueError, OSError):
            pass

    return 4096


def detect_memory_limit_mb() -> int:
    """探测当前环境有效内存上限 (MB)，同时兼顾宿主机物理内存与容器 cgroup 限额."""
    host_mb = _detect_host_memory_mb()
    candidates = [host_mb]

    # cgroup v2: /sys/fs/cgroup/memory.max
    cg2_raw = _read_text(Path("/sys/fs/cgroup/memory.max"))
    if cg2_raw and cg2_raw != "max":
        try:
            cg2_bytes = int(cg2_raw)
            if cg2_bytes > 0:
                candidates.append(cg2_bytes // (1024 * 1024))
        except ValueError:
            pass

    # cgroup v1: /sys/fs/cgroup/memory/memory.limit_in_bytes
    cg1_raw = _read_text(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if cg1_raw:
        try:
            cg1_bytes = int(cg1_raw)
            if 0 < cg1_bytes < (1 << 50) and cg1_bytes < host_mb * 1024 * 1024:
                candidates.append(cg1_bytes // (1024 * 1024))
        except ValueError:
            pass

    return max(256, min(candidates))


def compute_default_limits(
    cpu_count: Optional[int] = None,
    total_memory_mb: Optional[int] = None,
) -> Dict[str, int]:
    """根据 CPU 核数与可用内存推导安全的默认并发、内存预算和编译上限."""
    cpus = max(1, cpu_count if cpu_count is not None else detect_cpu_count())
    mem_mb = max(256, total_memory_mb if total_memory_mb is not None else detect_memory_limit_mb())

    if mem_mb <= 2560:
        # 2核2G 档位：为 OS、业务 Worker 与 go-judge 本体留足余量，防止双编译叠加 OOM
        max_memory_mb = min(700, max(384, int(mem_mb * 0.35)))
        compile_memory_mb = 384
    elif mem_mb <= 6144:
        # 4G 档位
        max_memory_mb = max(768, int(mem_mb * 0.50))
        compile_memory_mb = 512
    else:
        # 8G+ 档位
        max_memory_mb = max(2048, int(mem_mb * 0.55))
        compile_memory_mb = 512

    cpu_cap = max(1, cpus) if cpus <= 2 else max(2, cpus - 1)
    mem_cap = max(1, max_memory_mb // 256)
    max_concurrency = max(1, min(cpu_cap, mem_cap))

    return {
        "cpu_count": cpus,
        "total_memory_mb": mem_mb,
        "max_concurrency": max_concurrency,
        "max_memory_mb": max_memory_mb,
        "compile_memory_mb": compile_memory_mb,
    }


def scope_for_base_url(base_url: str) -> str:
    """将 Go Judge 服务地址归一化并生成稳定的限制器作用域名称."""
    normalized = base_url.strip().rstrip("/") or "http://127.0.0.1:5050"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return f"url-{digest}"


def default_limiter_dir() -> Path:
    """返回跨进程限制器状态目录，优先使用内存文件系统 (/dev/shm)."""
    env_dir = os.getenv("GO_JUDGE_LIMITER_DIR")
    if env_dir:
        return Path(env_dir)
    shm_dir = Path("/dev/shm")
    if shm_dir.is_dir() and os.access(shm_dir, os.W_OK | os.X_OK):
        return shm_dir / "sandbox-goj"
    return Path(tempfile.gettempdir()) / "sandbox-goj"


class LeaseHandle:
    """跨进程资源租约句柄；持有底层锁文件描述符直至 release() 被调用或进程退出."""

    def __init__(self, fd: int, path: Path, memory_mb: int) -> None:
        self._fd: Optional[int] = fd
        self.path = path
        self.memory_mb = memory_mb
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        """幂等释放租约：先删除租约文件再关闭文件描述符，避免并发观测到无锁残留文件."""
        with self._lock:
            if self._released:
                return
            self._released = True
            fd = self._fd
            self._fd = None
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
            except OSError:
                pass
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def __enter__(self) -> "LeaseHandle":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()

    def __del__(self) -> None:
        self.release()


class CrossProcessLimiter:
    """基于 flock 文件租约的单机多进程并发与内存预算协调器."""

    def __init__(
        self,
        max_concurrency: int,
        max_memory_mb: int,
        max_queue_size: int = 100,
        scope: str = "default",
        limiter_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        if not POSIX_FLOCK_AVAILABLE:
            raise RuntimeError("CrossProcessLimiter requires POSIX fcntl.flock")
        if max_concurrency < 1 or max_memory_mb < 1 or max_queue_size < 1:
            raise ValueError("Concurrency, memory budget, and queue capacity must be positive")

        self.max_concurrency = int(max_concurrency)
        self.max_memory_mb = int(max_memory_mb)
        self.max_queue_size = int(max_queue_size)

        sanitized = _SAFE_SCOPE_RE.sub("_", scope.strip()) or "default"
        self.scope = sanitized
        base_dir = Path(limiter_dir) if limiter_dir is not None else default_limiter_dir()
        self.root_dir = base_dir / self.scope
        self.leases_dir = self.root_dir / "leases"
        self.waiters_dir = self.root_dir / "waiters"
        self._coord_lock_path = self.root_dir / "coord.lock"
        self._thread_lock = threading.Lock()

        self.leases_dir.mkdir(parents=True, exist_ok=True)
        self.waiters_dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _coord_lock(self) -> Iterator[None]:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            fd = os.open(self._coord_lock_path, os.O_CREAT | os.O_RDWR, 0o666)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _read_json_fd(fd: int) -> Dict[str, Any]:
        os.lseek(fd, 0, os.SEEK_SET)
        chunks: List[bytes] = []
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _scan_live_entries(self, directory: Path) -> List[Tuple[Path, Dict[str, Any]]]:
        """在协调锁保护下扫描存活租约/等待者，自动清理已崩溃进程遗留的僵尸文件."""
        live: List[Tuple[Path, Dict[str, Any]]] = []
        try:
            entries = list(directory.iterdir())
        except FileNotFoundError:
            directory.mkdir(parents=True, exist_ok=True)
            return live

        for entry_path in entries:
            probe_fd: Optional[int] = None
            try:
                probe_fd = os.open(entry_path, os.O_RDWR)
            except FileNotFoundError:
                continue
            except OSError:
                continue

            try:
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    # 锁仍被持有 -> 对应 Worker 进程存活
                    data = self._read_json_fd(probe_fd)
                    live.append((entry_path, data))
                else:
                    # 获取锁成功 -> 持有者已退出或被 kill -9，立即回收僵尸文件
                    try:
                        os.unlink(entry_path)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass
            finally:
                try:
                    os.close(probe_fd)
                except OSError:
                    pass
        return live

    @staticmethod
    def _create_locked_file(
        directory: Path, prefix: str, suffix: str, payload: Dict[str, Any]
    ) -> Tuple[int, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        for _ in range(8):
            token = f"{prefix}-{os.getpid()}-{time.monotonic_ns()}-{uuid.uuid4().hex[:8]}{suffix}"
            path = directory / token
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o666)
            except FileExistsError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.write(fd, encoded)
                return fd, path
            except Exception:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        raise RuntimeError(f"Failed to allocate unique limiter file in {directory}")

    def _validate_request(self, memory_mb: int) -> None:
        if memory_mb < 0:
            raise ValueError("Task memory requirement must be non-negative")
        if memory_mb > self.max_memory_mb:
            raise CapacityError(
                f"Task memory requirement ({memory_mb} MB) exceeds limiter budget ({self.max_memory_mb} MB)"
            )

    def _try_acquire_locked(
        self,
        memory_mb: int,
        priority: int,
        own_waiter_id: Optional[str] = None,
        own_waiter_key: Optional[Tuple[int, str]] = None,
    ) -> Optional[LeaseHandle]:
        live_leases = self._scan_live_entries(self.leases_dir)
        live_waiters = self._scan_live_entries(self.waiters_dir)

        if len(live_leases) >= self.max_concurrency:
            return None

        used_memory_mb = sum(max(0, int(data.get("memory_mb", 0))) for _, data in live_leases)
        if used_memory_mb + memory_mb > self.max_memory_mb:
            return None

        for _, waiter in live_waiters:
            other_id = str(waiter.get("waiter_id", ""))
            if own_waiter_id is not None and other_id == own_waiter_id:
                continue
            other_priority = int(waiter.get("priority", 5))
            other_memory = max(0, int(waiter.get("memory_mb", 0)))
            other_key = (int(waiter.get("created_at_ns", 0)), other_id)

            if other_priority < priority:
                return None
            if other_priority == priority:
                other_fits = used_memory_mb + other_memory <= self.max_memory_mb
                if own_waiter_key is None:
                    if other_fits:
                        return None
                elif other_key < own_waiter_key and other_fits:
                    return None

        lease_payload = {
            "pid": os.getpid(),
            "memory_mb": int(memory_mb),
            "priority": int(priority),
            "acquired_at": time.time(),
        }
        fd, lease_path = self._create_locked_file(self.leases_dir, "lease", ".lease", lease_payload)
        return LeaseHandle(fd=fd, path=lease_path, memory_mb=int(memory_mb))

    def _register_waiter_locked(
        self, memory_mb: int, priority: int
    ) -> Tuple[int, Path, str, Tuple[int, str]]:
        live_waiters = self._scan_live_entries(self.waiters_dir)
        if len(live_waiters) >= self.max_queue_size:
            raise CapacityError(f"Scheduler queue is full (max: {self.max_queue_size})")

        waiter_id = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"
        created_at_ns = time.monotonic_ns()
        waiter_payload = {
            "pid": os.getpid(),
            "memory_mb": int(memory_mb),
            "priority": int(priority),
            "created_at_ns": created_at_ns,
            "waiter_id": waiter_id,
        }
        fd, waiter_path = self._create_locked_file(self.waiters_dir, "waiter", ".wait", waiter_payload)
        return fd, waiter_path, waiter_id, (created_at_ns, waiter_id)

    @staticmethod
    def _close_waiter(fd: int, path: Path) -> None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def get_state(self) -> Dict[str, int]:
        """获取当前跨进程实时状态（同步清理僵尸租约后返回）."""
        with self._coord_lock():
            live_leases = self._scan_live_entries(self.leases_dir)
            live_waiters = self._scan_live_entries(self.waiters_dir)
            used_memory_mb = sum(max(0, int(data.get("memory_mb", 0))) for _, data in live_leases)
            return {
                "in_flight": len(live_leases),
                "used_memory_mb": used_memory_mb,
                "queued": len(live_waiters),
            }

    def acquire_sync(
        self,
        memory_mb: int = 0,
        priority: int = 5,
        timeout: Optional[float] = None,
    ) -> LeaseHandle:
        """同步阻塞获取跨进程执行租约."""
        self._validate_request(memory_mb)
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)

        with self._coord_lock():
            handle = self._try_acquire_locked(memory_mb, priority)
            if handle is not None:
                return handle
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for Go Judge limiter slot")
            waiter_fd, waiter_path, waiter_id, waiter_key = self._register_waiter_locked(
                memory_mb, priority
            )

        delay = 0.005
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Timed out waiting for Go Judge limiter slot")
                    sleep_for = min(delay, remaining)
                else:
                    sleep_for = delay
                time.sleep(sleep_for)
                delay = min(0.03, delay * 1.5)

                with self._coord_lock():
                    handle = self._try_acquire_locked(
                        memory_mb,
                        priority,
                        own_waiter_id=waiter_id,
                        own_waiter_key=waiter_key,
                    )
                    if handle is not None:
                        return handle
        finally:
            self._close_waiter(waiter_fd, waiter_path)

    async def acquire_async(
        self,
        memory_mb: int = 0,
        priority: int = 5,
        timeout: Optional[float] = None,
    ) -> LeaseHandle:
        """异步等待获取跨进程执行租约（支持优先级感知与取消清理）."""
        self._validate_request(memory_mb)
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)

        with self._coord_lock():
            handle = self._try_acquire_locked(memory_mb, priority)
            if handle is not None:
                return handle
            if deadline is not None and time.monotonic() >= deadline:
                raise asyncio.TimeoutError("Timed out waiting for Go Judge limiter slot")
            waiter_fd, waiter_path, waiter_id, waiter_key = self._register_waiter_locked(
                memory_mb, priority
            )

        delay = 0.005
        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise asyncio.TimeoutError("Timed out waiting for Go Judge limiter slot")
                    sleep_for = min(delay, remaining)
                else:
                    sleep_for = delay
                await asyncio.sleep(sleep_for)
                delay = min(0.03, delay * 1.5)

                with self._coord_lock():
                    handle = self._try_acquire_locked(
                        memory_mb,
                        priority,
                        own_waiter_id=waiter_id,
                        own_waiter_key=waiter_key,
                    )
                    if handle is not None:
                        return handle
        finally:
            self._close_waiter(waiter_fd, waiter_path)
