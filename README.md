# mcp-servers

MCP servers, each an independent deployable service.

They live here rather than inside a consuming application on purpose: an MCP
server is a *capability behind a process boundary*, not a library. If it sat in
the application's source tree, nothing would stop someone importing it directly
and the boundary would quietly stop being real.

| Server | Capability |
|---|---|
| [`sec/`](sec/) | SEC EDGAR company, filing and XBRL data |

Consumers (for example `../duediligence`) install the published package or talk
to a deployed instance over HTTP. They never import this code.
