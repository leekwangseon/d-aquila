#!/usr/bin/env python3
"""Which cable of the InfiniBand network leads from where to where.

D-aquila copies this script to its servers together with disk-states.py, and the same timer starts it once a minute as root.
It writes a small file that node_exporter passes on, so nothing here listens on the network:

    fabric-links.py --out /var/lib/d-aquila/metrics/d-aquila-fabric.prom
    fabric-links.py --show     the same on the screen, nothing is written

The question goes through the whole network, so not every server asks it. Only these do: the one with D-aquila (--always), and those
on which the manager of the network (opensm) runs. And they ask only every ten minutes.

It only reads, with ibnetdiscover of the package infiniband-diags. Where that is missing, or no port is connected, it writes nothing.
It has to run with Python 3.6 and needs nothing else.
"""

import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


AGAIN = 570  # Seconds. The timer comes once a minute and is a little late at times.
ANSWER = 50  # Seconds that the question may take.
KEPT = 3600  # So long the last words stay when nothing can be asked any more.
MOST = 20000  # Cables. More would be too much for Prometheus.
PATHS = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Switch  41 "S-b8599f0300e2a1c4"    # "MF0;ib-sw01:MQM8700/U1" enhanced port 0 lid 1 lmc 0
BLOCK = re.compile(r'(?:Switch|Ca|Rt)\s+\d+\s+"([^"]+)"\s*#\s*"([^"]*)"')
# [1]  "H-b8599f0300a10b2c"[1](b8599f0300a10b2c)    # "gpu01 mlx5_0" lid 5 4xHDR
CABLE = re.compile(r'\[(\d+)\](?:\([0-9a-fA-F]+\))?\s+"([^"]+)"\[(\d+)\](?:\([0-9a-fA-F]+\))?(?:\s*#\s*(.*))?')
SPEED = re.compile(r"\b(\d+x(?:SDR|DDR|QDR|FDR10|FDR|EDR|HDR|NDR|XDR))\b")


def cables(text: str) -> list:
    """Every cable once: (one end, its name, its port, the other end, its name, its port, speed)."""
    names, found, here = {}, {}, ""
    for line in text.splitlines():
        block = BLOCK.match(line)
        if block:
            here = block.group(1)
            names[here] = block.group(2)
            continue
        cable = CABLE.match(line)
        if cable and here:
            port, there, far, more = cable.groups()
            speed = SPEED.search(more or "")
            # Both ends tell of it, so the order has to be the same each time.
            found[tuple(sorted(((here, int(port)), (there, int(far)))))] = speed.group(1) if speed else ""
    return [(one, names.get(one, ""), port, other, names.get(other, ""), far, speed) for ((one, port), (other, far)), speed in sorted(found.items())]


def quoted(value) -> str:
    return '"' + re.sub(r"[\x00-\x1f\x7f]+", " ", str(value)).replace("\\", "\\\\").replace('"', '\\"') + '"'


def as_text(found: list, now: float) -> str:
    lines = ["d_aquila_fabric_read_seconds %d" % now]
    for one, name, port, other, far_name, far, speed in found[:MOST]:
        labels = (("a", one), ("a_name", name), ("a_port", port), ("b", other), ("b_name", far_name), ("b_port", far), ("speed", speed))
        lines.append("d_aquila_fabric_link{%s} 1" % ",".join("%s=%s" % (key, quoted(value)) for key, value in labels))
    return "\n".join(lines) + "\n"


def connected(root: str = "") -> bool:
    """Whether a port of this server is part of an InfiniBand network."""
    for port in glob.glob(root + "/sys/class/infiniband/*/ports/*"):
        try:
            with open(port + "/link_layer") as layer, open(port + "/state") as state:
                if layer.read().strip() == "InfiniBand" and "ACTIVE" in state.read():
                    return True
        except OSError:
            continue
    return False


def manages(root: str = "") -> bool:
    for place in glob.glob(root + "/proc/[0-9]*/comm"):
        try:
            with open(place) as name:
                if name.read().strip() == "opensm":
                    return True
        except OSError:
            continue
    return False


def ask() -> str:
    """Nothing when nobody can tell. Half an answer would look like broken cables."""
    program = shutil.which("ibnetdiscover", path=PATHS)
    if not program:
        return ""
    try:
        done = subprocess.run([program], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=ANSWER, env={"PATH": PATHS, "LANG": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def write(path: str, text: str) -> None:
    handle, name = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".d-aquila-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.chmod(name, 0o644)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--out", metavar="FILE", help="write the text file for node_exporter; its folder has to be there")
    what.add_argument("--show", action="store_true", help="print it and write nothing")
    parser.add_argument("--always", action="store_true", help="ask also where the manager of the network does not run")
    options = parser.parse_args()
    if options.show:
        print(as_text(cables(ask()), time.time()), end="")
        return 0
    try:
        age = time.time() - os.path.getmtime(options.out)
    except OSError:
        age = None
    if age is None or not 0 <= age < AGAIN:
        found = cables(ask()) if connected() and (options.always or manages()) else []
        if found:
            write(options.out, as_text(found, time.time()))
        elif age is not None and age > KEPT:
            os.unlink(options.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
