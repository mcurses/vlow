"""docs/development.md lists every module in src/vlow, and nothing else."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_layout_lists_every_module():
    doc = (ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    block = doc.split("src/vlow/\n", 1)[1].split("\nnative/", 1)[0]
    listed = set(re.findall(r"[├└]── (\S+\.py)", block))
    on_disk = {p.name for p in (ROOT / "src" / "vlow").glob("*.py")} - {"__init__.py"}
    assert listed == on_disk, (
        f"missing from docs: {sorted(on_disk - listed)}; "
        f"listed but gone: {sorted(listed - on_disk)}"
    )
