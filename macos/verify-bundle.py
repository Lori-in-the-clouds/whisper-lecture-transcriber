import re
import subprocess
import sys
from pathlib import Path


bundle = Path(sys.argv[1])
minimum = tuple(int(part) for part in sys.argv[2].split("."))
mach_o = {
    b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
    b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
}
for path in bundle.rglob("*"):
    if not path.is_file() or path.is_symlink() or path.suffix == ".metallib":
        continue
    with path.open("rb") as handle:
        if handle.read(4) not in mach_o:
            continue
    load_commands = subprocess.check_output(["otool", "-arch", "arm64", "-l", str(path)], text=True)
    if not load_commands.startswith(str(path)):
        raise SystemExit(f"Missing arm64 architecture: {path}")
    version = re.search(r"^\s*minos (\d+(?:\.\d+)*)", load_commands, re.MULTILINE)
    if version and tuple(int(part) for part in version[1].split(".")[:2]) > minimum:
        raise SystemExit(f"{path.relative_to(bundle)} needs macOS {version[1]}. Rebuild with compatible wheels and Python.")
    for library in re.findall(r"^\s*name (/.*?) \(offset \d+\)$", load_commands, re.MULTILINE):
        if not library.startswith(("/usr/lib/", "/System/Library/")):
            raise SystemExit(f"{path.relative_to(bundle)} depends on a non-system library: {library}")
