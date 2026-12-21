"""Select one permitted logical CPU from each physical core for the Factory."""
import os
import sys
from pathlib import Path

def physical_cpus():
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        group = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text().strip()
        cores.setdefault(group, cpu)
    return list(cores.values())


def select_cpus(count):
    cores = physical_cpus()
    if not 1 <= count <= len(cores):
        raise ValueError(f"Factory requer de 1 a {len(cores)} núcleos físicos neste host.")
    return cores[:count]


if __name__ == "__main__":
    try:
        print(" ".join(map(str, select_cpus(int(sys.argv[1])))))
    except ValueError as exc:
        sys.exit(str(exc))
