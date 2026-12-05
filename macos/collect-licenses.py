import shutil
import sys
import sysconfig
from importlib.metadata import distributions
from pathlib import Path


destination = Path(sys.argv[1])
destination.mkdir(parents=True, exist_ok=True)
python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
shutil.copyfile(python_license, destination / "Python.txt")
for distribution in distributions():
    name = distribution.metadata["Name"]
    for path in distribution.files or []:
        if ".dist-info" not in str(path.parts[0]):
            continue
        if not (path.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")) or "licenses" in path.parts):
            continue
        target = destination.joinpath(name, *path.parts[1:])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(distribution.locate_file(path), target)
