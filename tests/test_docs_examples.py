"""文档防漂移：文档中的示例代码块必须与 examples/ 文件逐字节一致。

约定：镜像示例文件的文档代码块首行为 `# examples/<name>.py`。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)
HEADER_RE = re.compile(r"# examples/([A-Za-z0-9_]+\.py)")


def _doc_files():
    docs = [ROOT / "README.md"]
    docs.extend(sorted((ROOT / "docs").glob("*.md")))
    return [path for path in docs if path.is_file()]


def test_doc_example_blocks_match_files():
    checked = 0
    for doc in _doc_files():
        text = doc.read_text(encoding="utf-8")
        for block in BLOCK_RE.findall(text):
            lines = block.splitlines()
            if not lines:
                continue
            match = HEADER_RE.fullmatch(lines[0].strip())
            if not match:
                continue
            name = match.group(1)
            example_path = ROOT / "examples" / name
            assert example_path.is_file(), f"{doc.name} 引用了不存在的示例 {name}"
            expected = example_path.read_text(encoding="utf-8")
            assert block == expected, f"{doc.name} 的示例代码块与 examples/{name} 不一致"
            checked += 1
    assert checked >= 8, "带来源标记的文档示例代码块应至少覆盖 8 个示例"
