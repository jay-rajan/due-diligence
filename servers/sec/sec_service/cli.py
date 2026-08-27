"""`sec-mcp-probe` -- exercise the SEC capability directly, without MCP.

A third façade over the same SecService, for humans. It exists so you can tell
which side of a boundary a bug is on: if `sec-mcp-probe filings MSFT` works and
the MCP tool does not, the problem is in the protocol layer, not SEC access.
"""

from __future__ import annotations

import os
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(
    name="sec-mcp-probe",
    help="Probe the SEC capability directly.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err = Console(stderr=True)


def _die(exc: Exception | str) -> NoReturn:
    """NoReturn matters: without it every caller looks like it might fall
    through with an unbound variable, and type checkers say so."""
    err.print(f"[red]error[/red] {exc}")
    raise typer.Exit(1)


def _service():
    """Django has to be configured before the service layer can read settings."""
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    from .settings_sec import ConfigError

    try:
        from .service import get_service

        return get_service()
    except ConfigError as e:
        _die(e)


@app.command()
def company(ticker: str) -> None:
    """Resolve a ticker or name to a CIK, and show company metadata."""
    from .http import SecError

    svc = _service()
    try:
        info = svc.find_company(ticker)
    except SecError as e:
        _die(e)
    console.print(f"\n[bold]{info['name']}[/bold]  ({', '.join(info['tickers'])})")
    console.print(f"  CIK          {info['cik']}")
    console.print(f"  SIC          {info['sic']} — {info['sic_description']}")
    console.print(f"  exchanges    {', '.join(info['exchanges']) or '—'}")
    console.print(f"  FY end       {info['fiscal_year_end'] or '—'}\n")


@app.command()
def filings(
    ticker: str,
    form: Annotated[str, typer.Option("--form", help="Exact form type.")] = "10-K",
    years: Annotated[int, typer.Option("--years")] = 5,
    limit: Annotated[int, typer.Option("--limit")] = 20,
) -> None:
    """List a company's filings of one form type."""
    from .http import SecError

    svc = _service()
    try:
        result = svc.list_filings(ticker, form=form, years=years, limit=limit)
    except SecError as e:
        _die(e)

    table = Table(
        title=f"\n{result['company']['name']} — {form}, last {years}y", title_style="bold"
    )
    table.add_column("Filed", style="cyan")
    table.add_column("Period")
    table.add_column("Accession")
    table.add_column("Document", style="dim")
    for f in result["filings"]:
        table.add_row(
            f["filing_date"],
            f["report_date"] or "—",
            f["accession_number"],
            f["primary_document"] or "—",
        )
    console.print(table)
    if not result["filings"]:
        console.print("[yellow]no filings matched[/yellow]")


@app.command()
def filing(
    ticker: str,
    accession: Annotated[str, typer.Argument(help="Accession number from `filings`.")],
) -> None:
    """Metadata and size for one filing. The body is withheld by design."""
    from .http import SecError

    svc = _service()
    try:
        info = svc.get_filing(ticker, accession)
    except (SecError, LookupError) as e:
        _die(e)
    console.print(f"\n[bold]{info['form']}[/bold] {info['filing_date']}")
    console.print(f"  accession  {info['accession_number']}")
    console.print(f"  url        {info['url']}")
    console.print(f"  bytes      {info['bytes']:,}")
    console.print(f"[dim]  {info['note']}[/dim]\n")


@app.command()
def cache() -> None:
    """Show which cache backend is active and where it lives."""
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    from django.conf import settings

    cfg: dict = dict(settings.CACHES["default"])
    backend = str(cfg["BACKEND"]).rsplit(".", 1)[-1]
    console.print(f"\n  backend   {backend}")
    console.print(f"  location  {cfg.get('LOCATION') or '—'}")
    if backend != "RedisCache":
        console.print(
            "[yellow]  note[/yellow]  per-instance and ephemeral. Set REDIS_URL "
            "before running more than one instance.\n"
        )
    else:
        console.print("[green]  shared across instances[/green]\n")


if __name__ == "__main__":
    app()
