"""Write bounded demonstration artifacts without touching user source files."""

import json
import shutil
from pathlib import Path
from typing import Any


class RepairWorkspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()

    def prepare(self, source: Path, patched_source: str) -> dict[str, str]:
        self.root.mkdir(parents=True, exist_ok=True)
        suffix = source.suffix.lower() if source.suffix else ".cpp"
        original = self.root / f"original{suffix}"
        patched = self.root / f"patched{suffix}"
        source_resolved = source.resolve()
        if source_resolved in {original.resolve(), patched.resolve()}:
            raise ValueError("workspace artifact path would overwrite the source file")
        shutil.copyfile(source, original)
        patched.write_text(patched_source, encoding="utf-8")
        return {
            "original": str(original),
            "patched": str(patched),
            "repair": str(self.root / "repair.json"),
        }

    def write_result(self, result: dict[str, Any]) -> None:
        path = self.root / "repair.json"
        temporary = self.root / "repair.json.tmp"
        temporary.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
