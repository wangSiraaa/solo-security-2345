import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from synth_ime.engine import Device, MemoryStore


if __name__ == "__main__":
    device = Device(MemoryStore())
    device.set_base(["pavi luno", "pavi luno", "pavi soti"])
    device.set_current_user("reader-a")
    device.local_disable("luno")
    assert device.suggest("pavi ") == ["soti"]
    assert device.counts_for("pavi ") == {"luno": 2, "soti": 1}

    device.set_current_user("reader-b")
    assert device.suggest("pavi ") == ["luno", "soti"]
    print("One user's word filter changes only their visible suggestions.")
