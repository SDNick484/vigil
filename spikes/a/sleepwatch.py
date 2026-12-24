"""Leave running across a sleep: python3 sleepwatch.py. Prints how far each clock moved per tick, when they disagree."""

import time

CLOCKS = {
    "wall": time.CLOCK_REALTIME,
    "boot": time.CLOCK_BOOTTIME,
    "mono": time.CLOCK_MONOTONIC,
}
TICK = 5.0
prev = {n: time.clock_gettime(c) for n, c in CLOCKS.items()}
first = dict(prev)
print("started", time.strftime("%F %T"), f"boot-mono={prev['boot'] - prev['mono']:.3f}s", flush=True)
while True:
    time.sleep(TICK)
    now = {n: time.clock_gettime(c) for n, c in CLOCKS.items()}
    step = {n: now[n] - prev[n] for n in CLOCKS}
    if max(step.values()) - min(step.values()) > 0.5 or max(step.values()) > 2 * TICK:
        moved = " ".join(f"{n}=+{step[n]:.1f}s" for n in CLOCKS)
        total = " ".join(f"{n}=+{now[n] - first[n]:.1f}s" for n in CLOCKS)
        print(time.strftime("%F %T"), "JUMP", moved, "| since start", total, flush=True)
    prev = now
