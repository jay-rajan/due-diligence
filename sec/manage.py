#!/usr/bin/env python
"""Django's command-line utility.

NOTE ON runserver: it serves the WSGI application, which is Django alone --
the REST API at /api/, and NOT the MCP endpoint. MCP is mounted in
config/asgi.py, so it only exists under an ASGI server.

    manage.py runserver      REST only            (Django's dev server)
    sec-mcp-http             REST + MCP           (uvicorn, config.asgi)

That split is not an accident of our setup; it is what "MCP is an ASGI app"
actually means in practice. Use `manage.py check` and `manage.py shell` freely;
use sec-mcp-http to run the thing.
"""

import os
import sys


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Django is not importable. Is the virtualenv active? "
            "Try `uv run python manage.py ...`"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
