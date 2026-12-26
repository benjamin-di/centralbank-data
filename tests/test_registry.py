"""Offline entry-point check. Run as a script to exercise the published PyPI package."""

import asyncio
import json
import sys
import tomllib
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

ROOT = Path(__file__).resolve().parents[1]


def registry_command() -> list[str]:
    """Build the uvx invocation used by registry clients such as VS Code."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    server = json.loads((ROOT / "server.json").read_text())
    (package,) = server["packages"]
    assert server["name"] == "io.github.benjamin-di/centralbank-data"
    assert f"<!-- mcp-name: {server['name']} -->" in (ROOT / "README.md").read_text()
    assert server["version"] == package["version"] == project["version"]
    assert package["registryType"] == "pypi" and package["runtimeHint"] == "uvx"
    assert package["transport"] == {"type": "stdio"}
    assert package["identifier"] == project["name"]
    assert package["identifier"] in project["scripts"]
    args = []
    for arg in package["runtimeArguments"]:
        assert arg["type"] == "named"
        args.extend([arg["name"], arg["value"]])
    assert args == ["--python", "3.13", "--with", "centralbank-data[mcp]"]
    return ["uvx", *args, f"{package['identifier']}@{package['version']}"]


async def check_stdio(command: list[str]) -> None:
    transport = StdioTransport(command=command[0], args=command[1:])
    async with Client(transport) as client:
        tools = list(await client.list_tools())
    surfaces = json.loads((ROOT / "surface.json").read_text())["surfaces"]
    expected = sorted(s.removeprefix("mcp:") for s in surfaces if s.startswith("mcp:"))
    assert sorted(t.name for t in tools) == expected
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)
    print("Discovered", expected)


def test_registry_entry_point(tmp_path: Path) -> None:
    executable = registry_command()[-1].split("@")[0]
    installed = Path(sys.executable).parent / executable
    asyncio.run(check_stdio([str(installed), "--cache-dir", str(tmp_path)]))


if __name__ == "__main__":
    asyncio.run(check_stdio(registry_command()))
