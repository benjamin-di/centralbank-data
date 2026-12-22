"""Package version, read from installed metadata so pyproject.toml stays the only source."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("centralbank-data")
except PackageNotFoundError:  # pragma: no cover - running from an uninstalled source tree
    __version__ = "0+unknown"
