"""Zero-touch release pipeline: declarative config, AST instrumentation, pluggable compilation & packaging."""

from .compilers import (
    CompilerBackend,
    CythonModuleCompiler,
    NuitkaPackageCompiler,
    register_compiler,
)
from .config import (
    CompileConfig,
    LibraryConfig,
    OutputConfig,
    ReleaseConfig,
    ReleaseError,
    TelemetryConfig,
    init_release_config,
    load_release_config,
)
from .packager import ReleasePackager, ReleaseTreePackager, WheelPackager, register_packager
from .pipeline import ReleaseResult, release_project

__all__ = [
    "CompileConfig",
    "CompilerBackend",
    "CythonModuleCompiler",
    "LibraryConfig",
    "NuitkaPackageCompiler",
    "OutputConfig",
    "ReleaseConfig",
    "ReleaseError",
    "ReleasePackager",
    "ReleaseResult",
    "ReleaseTreePackager",
    "TelemetryConfig",
    "WheelPackager",
    "init_release_config",
    "load_release_config",
    "register_compiler",
    "register_packager",
    "release_project",
]
