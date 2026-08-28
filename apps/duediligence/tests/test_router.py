"""The multi-server router."""

import pytest

from duediligence.mcp import McpError, ToolSpec
from duediligence.mcp.router import DEFAULT_DENYLIST, McpRouter


class FakeClient:
    def __init__(self, tools, fail=False):
        self._tools = {n: ToolSpec(n, "", {"required": []}) for n in tools}
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []

    def list_tools(self, *, refresh: bool = False):
        if self.fail:
            raise McpError("server down")
        return self._tools

    def call(self, name, **kw):
        self.calls.append((name, kw))
        return {"ok": name}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def router(**servers) -> McpRouter:
    r = McpRouter({k: "http://x" for k in servers}, denylist={})
    r.clients = dict(servers)
    return r


def test_tools_are_namespaced_by_server():
    r = router(sec=FakeClient(["find_company"]), edgar=FakeClient(["get_insider_summary"]))
    assert set(r.list_tools()) == {"sec.find_company", "edgar.get_insider_summary"}


def test_colliding_names_both_survive():
    """Our server and stefanoamorelli's both publish get_company_facts, and
    they return different shapes. Shadowing one loses a capability for no
    reason; the planner should be able to choose."""
    r = router(sec=FakeClient(["get_company_facts"]), edgar=FakeClient(["get_company_facts"]))
    assert set(r.list_tools()) == {"sec.get_company_facts", "edgar.get_company_facts"}


def test_call_routes_to_the_named_server():
    sec, edgar = FakeClient(["x"]), FakeClient(["x"])
    r = router(sec=sec, edgar=edgar)
    r.call("edgar.x", a=1)
    assert edgar.calls == [("x", {"a": 1})] and sec.calls == []


def test_unqualified_name_resolves_when_unambiguous():
    """Pipeline steps ask for `find_company`; they should not need to know
    which server provides it."""
    sec = FakeClient(["find_company"])
    r = router(sec=sec, edgar=FakeClient(["other"]))
    r.call("find_company", ticker_or_name="MSFT")
    assert sec.calls[0][0] == "find_company"


def test_ambiguous_unqualified_name_is_refused_not_guessed():
    """Guessing would silently change which data a step reads."""
    r = router(sec=FakeClient(["get_company_facts"]), edgar=FakeClient(["get_company_facts"]))
    with pytest.raises(McpError, match="ambiguous"):
        r.call("get_company_facts", ticker="MSFT")


def test_a_dead_server_degrades_rather_than_aborting():
    """Losing insider-transaction tools should weaken the analysis, not end
    the run."""
    r = router(sec=FakeClient(["find_company"]), edgar=FakeClient([], fail=True))
    assert set(r.list_tools()) == {"sec.find_company"}
    assert r.servers_available() == ["sec"]


def test_all_servers_dead_is_an_error_that_says_how_to_start_them():
    r = router(sec=FakeClient([], fail=True))
    with pytest.raises(McpError, match="no MCP server is reachable") as e:
        r.list_tools()
    assert "uv run sec-mcp-http" in str(e.value)


def test_an_unreachable_server_is_recorded_not_just_logged():
    """A run that quietly lost its insider-data server produces a weaker
    answer, and the reader has to be told."""
    r = router(sec=FakeClient(["find_company"]), edgar=FakeClient([], fail=True))
    r.list_tools()
    assert "edgar" in r.unreachable
    assert "server down" in r.unreachable["edgar"]


def test_denylisted_tools_are_hidden_and_refused():
    """A third-party server has no reason to respect our context economics.
    Measured: 11K tokens of evidence gave 11 citations, 76K gave 1."""
    r = McpRouter({"edgar": "http://x"}, denylist={"edgar.big": "floods the context"})
    r.clients = {"edgar": FakeClient(["big", "small"])}
    assert set(r.list_tools()) == {"edgar.small"}
    with pytest.raises(McpError, match="floods the context"):
        r.call("edgar.big")


def test_the_default_denylist_explains_every_entry():
    """An exclusion without a reason is a decision nobody can revisit."""
    assert DEFAULT_DENYLIST
    assert all(len(v) > 25 for v in DEFAULT_DENYLIST.values())


def test_no_servers_configured_is_an_error():
    with pytest.raises(McpError, match="no MCP servers"):
        McpRouter({})
