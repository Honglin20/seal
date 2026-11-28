"""Public package binding; runtime lifecycle lives in seal.runtime.client."""

import json
from importlib.resources import files

from seal.runtime.client import Client

__all__ = ["Client", "bind"]


def bind(package: str) -> Client:
    """Read only the explicitly named package resource, never the working directory."""
    config = json.loads(files(package).joinpath("_seal_config.json").read_text(encoding="utf-8"))
    required = {"schema_version", "project", "stack", "version", "build_id", "endpoint", "enabled"}
    if not isinstance(config, dict) or set(config) != required or config["schema_version"] != 1:
        raise ValueError("unsupported SEAL package configuration")
    return Client(**{key: value for key, value in config.items() if key != "schema_version"})
