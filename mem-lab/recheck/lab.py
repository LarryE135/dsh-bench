"""Bindings for the local R2 archive. Run from mem-lab in a fresh Python process."""
import os
import sys
from pathlib import Path

from public_replay import BENCH

from .sessions import multiday

LAB = Path(os.environ.get("DSH_MEM_LAB", Path(__file__).resolve().parents[4] / "dsh-mem-lab")).resolve()
BASE = LAB / "runs/r2-all-20261219"
OUT = LAB / "runs/r3-review-20261219"
if not (BASE / "study.json").is_file():
    raise FileNotFoundError(f"Set DSH_MEM_LAB to the R2 lab root. Missing {BASE}")
# R2 prepends its original checkout to sys.path. Bind Python imports and the
# dataset to the executing snapshot even if that checkout changes mid-run.
import blind_sampling
sys.path.insert(0, str(BASE.with_name("plugin-pair-20261218-r1")))
import batch
batch.BENCH = BENCH
sys.path.insert(0, str(BASE))
import verified as archive
import run

sys.path[:0] = [str(BENCH.parent / "mem-lab"), str(BENCH)]
if archive.BENCH != BENCH or Path(blind_sampling.__file__).parent != BENCH.parent / "mem-lab":
    raise RuntimeError("Unexpected source tree for the reader or question bank")
if archive.B != BASE or not __debug__:
    raise RuntimeError("Use the frozen R2 modules with assertions enabled")


def runtime(version="0.3.0-rc.2"):
    folder = {"0.3.0-rc.2": "dsh-rc030-2", "0.3.0-rc.1": "dsh-rc030-1"}[version]
    path = LAB / "tools" / folder
    meta = archive.read(path / "node_modules/@deepseek-ai/dsh/package.json")
    if meta["version"] != version:
        raise ValueError("Wrong DSH version")
    return str(path)


def fixture(key):
    if key.startswith("xs"):
        return multiday(archive.JOBS["nn" + key[2:]][3])
    return archive.JOBS[key][3]


def persist(path, data):
    """Allow resumption, never silently overwrite original material."""
    if path.exists():
        if archive.read(path) != data:
            raise ValueError(f"Different contents already present in {path}")
    else:
        archive.save(path, data)
