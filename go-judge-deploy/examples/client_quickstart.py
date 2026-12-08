#!/usr/bin/env python3
"""Exercise the public sandbox_goj client against the local deployment."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from sandbox_goj import GoJudgeClient


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a small sandbox_goj client check against go-judge."
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("GO_JUDGE_API_BASE", "http://127.0.0.1:5050"),
    )
    args = parser.parse_args(argv)

    client = GoJudgeClient(base_url=args.base_url)
    print(f"go-judge: {client.get_version()}")

    samples = [
        ("python", 'print("hello from Python")'),
        ("c", '#include <stdio.h>\nint main(void) { puts("hello from C"); return 0; }\n'),
        ("cpp", '#include <iostream>\nint main() { std::cout << "hello from C++\\n"; }\n'),
    ]
    failed = False
    for language, source in samples:
        result = client.run_code(source, language=language)
        print(f"{language}: {result['status']} {result['stdout'].rstrip()}")
        failed |= result["status"] != "Accepted"

    file_id = client.upload_file("example.txt", "sandbox-goj file API\n")
    try:
        content = client.download_file(file_id)
        if content != b"sandbox-goj file API\n":
            raise RuntimeError(f"unexpected downloaded content: {content!r}")
        print(f"file API: {file_id}")
    finally:
        client.delete_file(file_id)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
