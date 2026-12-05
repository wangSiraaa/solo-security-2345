import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from synth_ime.engine import Device, MemoryStore


if __name__ == "__main__":
    device = Device(MemoryStore())
    leaving_member = "a" * 64
    remaining_member = "b" * 64
    device.learn(leaving_member, ["nava tesi", "nava sele"])
    device.learn(remaining_member, ["nava tesi"])

    assert device.counts_for("nava ") == {"tesi": 2, "sele": 1}
    device.exit(leaving_member)
    assert device.counts_for("nava ") == {"tesi": 1}
    print("Shared transition survives member exit at the remaining count.")
