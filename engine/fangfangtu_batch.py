"""Bind each panel to its inputs, outputs, code and run ID without changing CSVs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from engine.constants import COST_PER_SIDE, TICK_SIZE
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_patterns import RISK


def digest(path):
    with path.open("rb") as stream:
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(stream, "sha256").hexdigest()
        result = hashlib.sha256()
        for chunk in iter(lambda: stream.read(262144), b""):
            result.update(chunk)
        return result.hexdigest()


def source():
    folder = Path(__file__).resolve().parent
    paths = list(folder.glob("fangfangtu*.py")) + [
        folder / (name + ".py") for name in ("constants", "costs", "stress", "calendar")
    ]
    return {f.name: digest(f) for f in paths}


def revision():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


@contextmanager
def stage(out, panel, operation):
    """Serialize writers. Publish manifest last so interrupted batches fail validation."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{panel}_run.json"
    with (
        closing(sqlite3.connect(out / f".{panel}.lock", timeout=120)) as db,
        TemporaryDirectory(dir=out) as temp,
    ):
        db.execute("BEGIN IMMEDIATE")
        folder = Path(temp)
        if operation == "compare":
            batch = {
                "run_id": uuid4().hex,
                "panel": panel,
                "commit": revision(),
                "source": source(),
                "symbols": list(DEFAULT_SYMBOLS),
                "risk": RISK,
                "tick": TICK_SIZE,
                "fee": COST_PER_SIDE,
            }
        else:
            if not path.exists():
                raise ValueError(
                    f"Missing run manifest. Rerun compare for {panel} in a new output directory."
                )
            batch = json.loads(path.read_text())
            if batch["panel"] != panel or source() != batch["source"]:
                raise ValueError("Panel or engine changed since compare")
            required = ["compare"]
            if operation == "diagnostics" and "V12.3" in batch["versions"]:
                required.append("audit")
            for step in required:
                if step not in batch:
                    raise ValueError(f"Run {step} before {operation}")
                for name, expected in batch[step].items():
                    if digest(out / name) != expected:
                        raise ValueError(f"Stale or modified result: {name}")
            if operation == "audit":
                batch.pop("diagnostics", None)
        yield folder, batch
        outputs = list(folder.iterdir())
        batch[operation] = {f.name: digest(f) for f in outputs}
        stamp = folder / path.name
        stamp.write_text(json.dumps(batch, indent=2, sort_keys=True))
        for f in outputs:
            f.replace(out / f.name)
        stamp.replace(path)
