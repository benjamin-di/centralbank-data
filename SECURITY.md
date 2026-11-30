# Security

Use GitHub's private vulnerability reporting for security issues. Never publish API keys, bearer tokens, or private deployment details in a public issue.

## Scope & Boundaries

- `centralbank-data` is a **read-only** client for public central bank statistical APIs.
- All network calls pass through a single host-allowlisted transport module; redirects to non-allowlisted hosts are refused.
- Provider-supplied text (dataset titles, dimension labels, footnotes) is treated as untrusted data and sanitized before returning to MCP clients.
- When running the optional HTTP MCP server remotely, bind behind TLS and an authenticating reverse proxy or gateway. Do not expose unauthenticated HTTP endpoints to untrusted networks.
- Statistical data is returned for informational and analytical purposes only and is not investment advice.
