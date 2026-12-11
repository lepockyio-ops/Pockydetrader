"""仓库里的 JSON 文件不能是空的、必须能解析（2026-12-08 的同步曾把 17 个配置清空）。"""
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = [ROOT / p for p in subprocess.run(["git", "ls-files", "*.json"], cwd=ROOT, capture_output=True,
                                          text=True).stdout.split()] if (ROOT / ".git").exists() else \
    sorted(p for p in ROOT.rglob("*.json") if "user_data/data" not in str(p) and ".git" not in p.parts)


@pytest.mark.parametrize("f", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_json_not_empty_and_parses(f):
    text = f.read_text("utf-8")
    assert text.strip(), f"{f.name} 是空文件"
    json.loads(text)
