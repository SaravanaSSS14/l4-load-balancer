"""Target-tracking autoscaler for one run, started next to the experiment.

    python scripts/autoscale.py <run_dir> [--start 2] [--min 2] [--max 10] [--target 0.6] [--period 3]

Every period it reads what the running backends logged since its last look
(one line per request, with the service time), turns that into utilisation
= busy time / (period x workers), and sizes the pool so the average would sit
at the target:

    desired = ceil(n x utilisation / target)

which is the rule cloud target-tracking autoscalers use. It scales out at
once (then waits one period for the new backends to boot) and scales in one
backend at a time, only after three periods in a row asked for fewer. It
starts and stops backend containers with docker compose, exactly like the
churn script, and the LB is not told: it notices through its health checks.

Each decision goes to autoscale.csv; starts and stops go to churn.csv in the
churn script's format, so the churn analyses work on these runs unchanged.
"""

import argparse
import math
import subprocess
import time
from pathlib import Path

WORKERS = 2  # per backend, as in the configs


class Tail:
    """Follows one backend's request log and returns the new service times."""

    def __init__(self, path):
        self.path, self.pos, self.rest = path, 0, ""

    def read(self):
        try:
            with open(self.path) as f:
                f.seek(self.pos)
                data = f.read()
                self.pos = f.tell()
        except FileNotFoundError:
            return []
        lines = (self.rest + data).split("\n")
        self.rest = lines.pop()
        out = []
        for line in lines:
            parts = line.split(",")
            if len(parts) == 9 and parts[8].isdigit():
                out.append(int(parts[8]))
        return out


def compose(action, names, run_dir):
    if not names:
        return
    ts = int(time.time() * 1000)
    with open(run_dir / "churn.csv", "a") as f:
        for b in names:
            f.write(f"{ts},{b},{action}\n")
    cmd = ["docker", "compose", action] + (["-t", "0"] if action == "stop" else []) + names
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--start", type=int, default=2)
    ap.add_argument("--min", type=int, default=2)
    ap.add_argument("--max", type=int, default=10)
    ap.add_argument("--target", type=float, default=0.6)
    ap.add_argument("--period", type=float, default=3.0)
    a = ap.parse_args()

    names = [f"backend-{i}" for i in range(1, a.max + 1)]
    up, spare = names[:a.start], names[a.start:]
    tails = {b: Tail(a.run_dir / f"{b}.csv") for b in names}
    for t in tails.values():
        t.read()  # skip anything logged before we started

    (a.run_dir / "churn.csv").write_text("ts_unix_ms,backend,action\n")
    log = open(a.run_dir / "autoscale.csv", "w", buffering=1)
    log.write("ts_unix_ms,backends,utilisation,desired,action\n")

    quiet = cooldown = 0
    next_t = time.time() + a.period
    while True:
        time.sleep(max(0.0, next_t - time.time()))
        next_t += a.period
        busy_s = sum(sum(tails[b].read()) for b in up) / 1e6
        for b in spare:
            tails[b].read()
        n = len(up)
        util = busy_s / (a.period * WORKERS * n)
        desired = max(a.min, min(a.max, math.ceil(n * util / a.target - 1e-9)))
        action = ""
        if cooldown:
            cooldown -= 1
        elif desired > n:
            add, spare = spare[:desired - n], spare[desired - n:]
            compose("start", add, a.run_dir)
            up += add
            quiet, cooldown, action = 0, 1, f"out+{len(add)}"
        elif desired < n:
            quiet += 1
            if quiet >= 3:
                b = up.pop()
                compose("stop", [b], a.run_dir)
                spare.insert(0, b)
                quiet, action = 0, "in-1"
        else:
            quiet = 0
        log.write(f"{int(time.time() * 1000)},{n},{util:.3f},{desired},{action}\n")


if __name__ == "__main__":
    main()
