# examples/quickstart_sync.py
"""同步快速上手：用 run_code 执行 Python 与 C 代码并读取评测结果。"""

from sandbox_goj import run_code


def main():
    py_result = run_code('print("Hello GoJudge")', language="python")
    print("Python:", py_result["status"], repr(py_result["stdout"]))
    print("耗时(ms):", py_result["time_ms"], "内存(kB):", py_result["memory_kb"])

    c_result = run_code(
        '#include <stdio.h>\nint main(void) { puts("Hello from C"); return 0; }',
        language="c",
    )
    print("C:", c_result["status"], repr(c_result["stdout"]))
    return {"python": py_result, "c": c_result}


if __name__ == "__main__":
    main()
