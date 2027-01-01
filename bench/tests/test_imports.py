import pkgutil
import subprocess
import sys

import ssebench

MODULES = sorted(
    info.name
    for info in pkgutil.walk_packages(ssebench.__path__, prefix="ssebench.")
    if info.name != "ssebench.__main__"
)


# Forgetting every ssebench module before each import shows an import cycle that an earlier import would hide.
IMPORT_EACH_FRESH = """
import importlib, sys
for module in sys.argv[1:]:
    for name in [n for n in sys.modules if n == "ssebench" or n.startswith("ssebench.")]:
        del sys.modules[name]
    try:
        importlib.import_module(module)
    except Exception as e:
        print(module, repr(e))
"""


def test_module_imports() -> None:
    result = subprocess.run([sys.executable, "-c", IMPORT_EACH_FRESH, *MODULES], capture_output=True, text=True)
    assert (result.returncode, result.stdout) == (0, ""), result.stdout + result.stderr
