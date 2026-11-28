"""Compile and exercise a real extension without changing the source project."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", default=".work/cython-probe")
    parser.add_argument("--compiler", default=None)
    args = parser.parse_args()
    root = Path(args.directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "native_probe.py").write_text(
        "def identity(value, *, scale=2):\n    return value\n\n"
        "def fail(error):\n    raise error\n\n"
        "class Example:\n    def method(self, value=3):\n        return value\n",
        encoding="utf-8",
    )
    (root / "setup.py").write_text(
        "from setuptools import setup\nfrom Cython.Build import cythonize\n"
        "setup(name='seal-native-probe', ext_modules=cythonize('native_probe.py', "
        "compiler_directives={'language_level':3,'binding':True,'embedsignature':True}))\n",
        encoding="utf-8",
    )
    command = [sys.executable, "setup.py", "build_ext", "--inplace"]
    if args.compiler:
        command.append("--compiler=" + args.compiler)
    if args.compiler == "mingw32" and sys.maxsize > 2**32:
        command.append("--define=MS_WIN64")
    subprocess.run(command, cwd=root, check=True)
    verification = """
import functools, inspect, json
import native_probe as n
assert n.__file__.endswith(('.pyd', '.so')), n.__file__
assert inspect.signature(n.identity).parameters['scale'].default == 2
obj = object()
assert n.identity(obj) is obj
seen = {}
def decorate(fn):
    signature = inspect.signature(fn)
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        seen.update(bound.arguments)
        return fn(*args, **kwargs)
    return wrapper
assert decorate(n.identity)(obj) is obj
assert seen['scale'] == 2
assert decorate(n.Example().method)() == 3
error = RuntimeError('business exception')
try:
    decorate(n.fail)(error)
except RuntimeError as caught:
    assert caught is error
else:
    raise AssertionError('exception lost')
print(json.dumps({'module': n.__file__, 'signature': str(inspect.signature(n.identity)),
                  'identity': True, 'exception_identity': True, 'method': True}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", verification], cwd=root, check=True, text=True, capture_output=True
    )
    print(completed.stdout)
    (root / "evidence.json").write_text(completed.stdout, encoding="utf-8")


if __name__ == "__main__":
    main()
