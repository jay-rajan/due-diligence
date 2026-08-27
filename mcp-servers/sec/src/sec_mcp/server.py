"""MCP server entry point. Arrives in milestone 3.

The SEC layer beneath it is complete and usable now -- see cli.py
(`sec-mcp-probe`). What is missing is the protocol surface: tool definitions,
their JSON schemas, and the stdio transport that carries them.
"""

from __future__ import annotations

import sys


def main() -> int:
    sys.stderr.write(
        "sec-mcp: the MCP protocol surface is not implemented yet "
        "(milestone 3).\nThe SEC layer works today -- try `sec-mcp-probe "
        "filings MSFT`.\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
