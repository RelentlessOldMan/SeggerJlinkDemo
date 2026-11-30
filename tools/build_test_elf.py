"""Build tests/elf/vars.elf (DWARF 4) and vars5.elf (DWARF 5) with the Arm GNU toolchain.

The ELFs are committed, so the tests don't need the toolchain; rebuild only after changing
tests/elf/vars.c or link.ld.

usage: python tools/build_test_elf.py [--gcc <path to arm-none-eabi-gcc>]
"""
import argparse
import pathlib
import shutil
import subprocess

ELF = pathlib.Path(__file__).resolve().parent.parent / "tests" / "elf"
FLAGS = ["-mcpu=cortex-m4", "-mthumb", "-O0", "-nostdlib", "-ffreestanding",
         "-fno-common", "-Wl,--build-id=none"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gcc", default=shutil.which("arm-none-eabi-gcc") or "arm-none-eabi-gcc")
    a = ap.parse_args()
    gcc = shutil.which(a.gcc) or a.gcc
    # Keep build-machine paths (build directory, toolchain install) out of the debug info.
    prefix = pathlib.Path(gcc).resolve().parent.parent
    maps = []
    for old, new in ((ELF, "."), (prefix, "/toolchain")):
        for form in {str(old), old.as_posix()}:
            maps.append(f"-fdebug-prefix-map={form}={new}")
    for name, dwarf in (("vars.elf", "-gdwarf-4"), ("vars5.elf", "-gdwarf-5")):
        cmd = [gcc, *FLAGS, *maps, dwarf, "-T", "link.ld", "-o", name, "vars.c"]
        subprocess.run(cmd, cwd=ELF, check=True)
        print("built", ELF / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
