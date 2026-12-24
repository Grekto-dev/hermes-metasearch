"""Keep the local services running where systemd cannot: Windows, containers, some WSL setups. Standard library only.

Reads etc/services.json beside this file, starts each command without a window and restarts it when it dies. Output is discarded:
SearXNG's warnings quote the search text. `hermes metasearch setup` installs, starts and stops this program.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PID = BASE / "etc/launcher.pid"


def main() -> None:
    commands = json.loads((BASE / "etc/services.json").read_text("utf-8"))
    PID.write_text(str(os.getpid()), "utf-8")
    running, retry = {}, {c["name"]: 0.0 for c in commands}
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}

    def stop(*_) -> None:
        for process in running.values():
            process.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    while True:
        for command in commands:
            name, process = command["name"], running.get(command["name"])
            if (process is None or process.poll() is not None) and time.monotonic() >= retry[name]:
                retry[name] = time.monotonic() + 15  # a service that cannot start is tried four times a minute, not in a tight loop
                try:
                    running[name] = subprocess.Popen(command["argv"], cwd=command["cwd"], env={**os.environ, **command["env"]},
                                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
                except OSError:
                    pass
        time.sleep(2)


if __name__ == "__main__":
    main()
