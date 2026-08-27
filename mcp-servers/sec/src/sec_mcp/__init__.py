"""SEC EDGAR access, packaged as an MCP server.

This package owns everything SEC-specific: the User-Agent policy, rate limiting,
the on-disk cache, XBRL tag normalisation. Nothing above the MCP boundary needs
to know any of it -- which is the test of whether the boundary is drawn in the
right place.
"""

__version__ = "0.1.0"
