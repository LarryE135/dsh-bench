import os
import subprocess
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
# Pin model and cache storage before importing any plugin dependencies.
os.environ["HF_HOME"] = str(LAB / "tools" / "hf")
os.environ["HF_HUB_CACHE"] = str(LAB / "tools" / "hf" / "hub")
os.environ["TRANSFORMERS_CACHE"] = str(LAB / "tools" / "hf" / "transformers")
os.environ["XDG_CACHE_HOME"] = str(LAB / "tools" / "xdg-cache")

REAL = os.environ.get("MEMSEARCH_EXE") or LAB / "tools" / "bin" / ("memsearch.exe" if os.name == "nt" else "memsearch")
URI = os.environ["MEMSEARCH_TEST_URI"]
COLLECTION = os.environ.get("MEMSEARCH_TEST_COLLECTION", "ms_test")

args = sys.argv[1:]
if args[:3] == ["config", "get", "milvus.uri"]:
    print(URI)
    raise SystemExit(0)
if args[:3] == ["config", "get", "milvus.collection"]:
    print(COLLECTION)
    raise SystemExit(0)

# During capture we only need the markdown write; the bridge indexes once in
# /maintain and before /retrieve, so per-turn background indexing is skipped.
if args and args[0] == "index" and os.environ.get("MEMSEARCH_NO_INDEX") == "1":
    print("index skipped (MEMSEARCH_NO_INDEX=1)")
    raise SystemExit(0)

# Remove any caller-supplied milvus uri, then pin the isolated one.
cleaned = []
i = 0
while i < len(args):
    if args[i] == "--milvus-uri" and i + 1 < len(args):
        i += 2
        continue
    cleaned.append(args[i])
    i += 1
if cleaned and cleaned[0] in ("index", "search", "watch", "stats", "reset"):
    cleaned += ["--milvus-uri", URI]

raise SystemExit(subprocess.call([str(REAL), *cleaned]))
