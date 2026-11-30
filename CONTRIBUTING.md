# Contributing

Contributions are welcome — especially European central bank adapters, curated macro series mappings, and regression tests for provider API quirks.

## How changes land

This repository is the maintained public source for `centralbank-data`. Open issues and pull requests directly here.

- Keep core dependencies minimal (`httpx` and `defusedxml` only; `[mcp]` remains an optional extra).
- All network I/O must go through `src/centralbank_data/transport.py` with explicit host allowlists declared in `src/centralbank_data/provider_definitions/<provider>.toml`.
- Keep tests offline: use synthetic or recorded public statistical fixtures and gate any live-API smoke tests with `@pytest.mark.live`.
- When adding or updating a provider, update [docs/PROVIDERS.md](docs/PROVIDERS.md) and [docs/CENTRAL_BANKS.md](docs/CENTRAL_BANKS.md).
