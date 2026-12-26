"""Optional FastMCP 4 MCP server adapter for centralbank-data."""

import sys
from importlib.util import find_spec


def main() -> int:
    """Start the optional server from either console script."""
    if find_spec("fastmcp") is None:
        print('Install MCP support with pip install "centralbank-data[mcp]".', file=sys.stderr)
        return 1

    from centralbank_data.mcp.server import main as serve

    return serve()
