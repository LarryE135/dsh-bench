"""R-09: plugin CPU done in a child process is invisible to SubprocessPluginAdapter.cpu_seconds()
(/proc/<shim pid>/stat utime+stime only; cutime/cstime and detached grandchildren are ignored)."""
import subprocess, sys
from adapters.baselines import FullStateMemoryAdapter
class Offload(FullStateMemoryAdapter):
    def ingest_turn(self, e):
        subprocess.run([sys.executable, "-c", "x=0\nfor i in range(3_000_000): x+=i"])
        super().ingest_turn(e)
class Inline(FullStateMemoryAdapter):
    def ingest_turn(self, e):
        x = 0
        for i in range(3_000_000): x += i
        super().ingest_turn(e)
