"""Both façades must expose the same capability.

SecService stops the two surfaces sharing logic from drifting. It does NOT stop
a façade forgetting to expose something -- which is exactly what happened:
get_filing existed as an MCP tool with no REST equivalent, and nothing caught
it. This does.

The service layer is the source of truth. Every public method on SecService is
a capability, and a capability that only one façade exposes is a bug unless it
is listed below with a reason.
"""

import asyncio
import inspect

import pytest
from django.urls import get_resolver

from sec_service.service import SecService

# Capabilities that legitimately belong to one façade only.
REST_ONLY = {
    "health": "Infrastructure liveness for a load balancer. A model has no "
              "reason to ask whether the server is up -- if it were not, the "
              "call would not have arrived.",
}
MCP_ONLY: dict[str, str] = {}


def service_capabilities() -> set[str]:
    return {
        name
        for name, member in inspect.getmembers(SecService, inspect.isfunction)
        if not name.startswith("_")
    }


def mcp_tool_names() -> set[str]:
    from mcp_face.server import mcp

    return {t.name for t in asyncio.run(mcp._list_tools())}


def rest_route_names() -> set[str]:
    resolver = get_resolver()
    return {
        name
        for name in resolver.reverse_dict
        if isinstance(name, str)
    }


def test_every_service_capability_has_an_mcp_tool():
    missing = service_capabilities() - mcp_tool_names() - set(MCP_ONLY)
    assert not missing, (
        f"SecService exposes {sorted(missing)} but no MCP tool does. "
        f"Add the tool, or list it in MCP_ONLY with a reason."
    )


def test_every_service_capability_has_a_rest_route():
    """This is the test that would have caught get_filing."""
    missing = service_capabilities() - rest_route_names() - set(REST_ONLY)
    assert not missing, (
        f"SecService exposes {sorted(missing)} but no REST route does. "
        f"Add the view, or list it in REST_ONLY with a reason."
    )


def test_facades_expose_the_same_set():
    only_mcp = mcp_tool_names() - rest_route_names() - set(MCP_ONLY)
    only_rest = rest_route_names() - mcp_tool_names() - set(REST_ONLY)
    assert not only_mcp, f"MCP-only, undocumented: {sorted(only_mcp)}"
    assert not only_rest, f"REST-only, undocumented: {sorted(only_rest)}"


@pytest.mark.parametrize("name,reason", sorted(REST_ONLY.items()))
def test_single_facade_exceptions_are_justified(name, reason):
    """An exception with no reason is drift wearing a disguise."""
    assert len(reason) > 40, f"{name} needs a real justification, not {reason!r}"
