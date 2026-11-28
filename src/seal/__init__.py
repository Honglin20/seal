"""SEAL: selective compilation and durable, explicit usage telemetry."""
from seal.api import Client, bind
from seal.records import Metric

__all__ = ["Client", "Metric", "bind"]
__version__ = "0.1.0"
