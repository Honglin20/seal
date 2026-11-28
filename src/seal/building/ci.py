"""Generate a reviewable cibuildwheel workflow without publishing anything."""

from pathlib import Path

from .project import BuildError, load_project


def init_ci(path: str | Path, provider: str = "github") -> Path:
    if provider != "github":
        raise BuildError("Only the github CI provider is supported")
    project = load_project(path)
    target = project.root / ".github/workflows/seal-wheels.yml"
    content = """name: Protected wheels
on:
  workflow_dispatch:
  push:
    tags: ['v*']
jobs:
  wheels:
    strategy:
      fail-fast: false
      matrix:
        os: [ubuntu-latest, windows-latest]
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: python -m pip install 'cibuildwheel>=3.4,<4'
      - run: python -m cibuildwheel --output-dir wheelhouse
        env:
          CIBW_BUILD: 'cp311-* cp312-* cp313-*'
          CIBW_SKIP: '*-musllinux* *-win32 *-manylinux_i686'
          CIBW_ARCHS_LINUX: x86_64
          CIBW_ARCHS_WINDOWS: AMD64
          CIBW_BUILD_FRONTEND: build
          CIBW_TEST_COMMAND: 'python -c "import PACKAGE"'
          SEAL_TELEMETRY: 'off'
      - uses: actions/upload-artifact@v4
        with:
          name: wheels-${{ matrix.os }}
          path: wheelhouse/*.whl
""".replace("PACKAGE", project.package)
    if target.exists():
        if target.read_text(encoding="utf-8") != content:
            raise BuildError("Existing workflow differs; refusing overwrite")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target
