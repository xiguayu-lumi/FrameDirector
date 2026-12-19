# -*- coding: utf-8 -*-
"""全仓排雷体检脚本：扫描 .py/.js/.html/.css/.sql 的坏文件与占位实现。"""
import os
import sys
import json

ROOT = r"E:/for hacksflow"
EXTENSIONS = {".py", ".js", ".html", ".css", ".sql"}


def is_placeholder_only(code: str) -> bool:
    lines = [l.strip() for l in code.splitlines()]
    lines = [l for l in lines if l and not l.startswith("#")]
    if not lines:
        return True
    allowed = {"pass", "return", "raise NotImplementedError", "raise NotImplementedError()", "TODO", "pass  # TODO"}
    meaningful = [l for l in lines if l not in allowed]
    return len(meaningful) == 0


def main():
    results = {"zero_byte": [], "nul_byte": [], "placeholder": [], "truncated": []}
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in {".git", ".venv", "node_modules", "__pycache__", ".acode", ".agents", ".codex"}]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext in EXTENSIONS:
                files.append(os.path.join(dirpath, fn))

    for path in sorted(files):
        rel = os.path.relpath(path, ROOT)
        size = os.path.getsize(path)
        if size == 0:
            results["zero_byte"].append(rel)
            continue
        with open(path, "rb") as f:
            data = f.read()
        if b"\x00" in data:
            results["nul_byte"].append(rel)
        # 截断检测：以常见未闭合符号粗略判断（仅文本文件）
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("utf-8", "replace")
        if text.rstrip().endswith((".", ",", "(", "[", "{", ":", "def", "class")):
            results["truncated"].append(rel)
        if is_placeholder_only(text):
            results["placeholder"].append(rel)

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
