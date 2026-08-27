"""The application must not import the MCP server.

When the two lived in sibling repositories the boundary was structural: you
could not import what was not on the path. In one repository that protection is
gone, and nothing stops someone writing `from sec_service.service import
get_service` in a hurry. It would work. It would also delete the entire point of
the architecture -- the app would be a library consumer, not an MCP client, and
none of the process isolation, independent deployment or protocol would mean
anything.

So the boundary is a test now, which is stronger than a directory layout: it
states the rule and fails when it is broken, instead of relying on nobody
noticing that the import would resolve.

The app reaches SEC data ONLY by talking to the server:
  * spawning `sec-mcp` and speaking JSON-RPC over stdio, or
  * calling a deployed instance over HTTP.
"""

import ast
from pathlib import Path

import pytest

APP_SRC = Path(__file__).resolve().parents[1] / "src" / "duediligence"

# Anything shipped by servers/sec. Importing any of it is the violation.
SERVER_MODULES = {"sec_service", "mcp_face", "config"}


def python_files() -> list[Path]:
    return sorted(APP_SRC.rglob("*.py"))


def imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:      # absolute imports only
                roots.add(node.module.split(".")[0])
    return roots


def test_there_are_files_to_check():
    """Guard against this suite passing because it found nothing."""
    assert python_files(), f"no python files under {APP_SRC}"


@pytest.mark.parametrize("path", python_files(), ids=lambda p: p.name)
def test_app_does_not_import_the_server(path: Path):
    leaked = imported_roots(path) & SERVER_MODULES
    assert not leaked, (
        f"{path.relative_to(APP_SRC)} imports {sorted(leaked)} from servers/sec.\n"
        f"The application must reach SEC data over MCP, not by importing the "
        f"server. If this is deliberate, the architecture changed and this test "
        f"should be deleted on purpose -- not edited to pass."
    )


def test_app_declares_no_dependency_on_the_server():
    """The import test catches code; this catches packaging."""
    import tomllib

    pyproject = APP_SRC.parents[1] / "pyproject.toml"
    cfg = tomllib.loads(pyproject.read_text())
    deps = " ".join(cfg["project"].get("dependencies", []))
    assert "sec-mcp" not in deps and "sec_service" not in deps, (
        "apps/duediligence must not depend on the server package"
    )
