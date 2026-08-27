"""`sec-mcp-probe` -- exercise the SEC layer directly, without MCP in the way.

Two reasons this exists:

  1. Milestone 2 has to be demonstrable before the MCP server exists.
  2. When something breaks later, you need to know which side of the boundary
     it broke on. If `sec-mcp-probe filings MSFT` works and the MCP tool does
     not, the bug is in the MCP layer, not in SEC access.
"""

from __future__ import annotations

import logging
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from .companies import CompanyLookup
from .filings import FilingIndex
from .http import SecError, SecHttpClient
from .settings_sec import ConfigError, SecSettings

app = typer.Typer(
    name="sec-mcp-probe",
    help="Probe the SEC layer directly.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err = Console(stderr=True)


def _client(verbose: bool = False) -> SecHttpClient:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(levelname)-7s %(name)s: %(message)s",
    )
    try:
        return SecHttpClient(SecSettings.from_env())
    except ConfigError as e:
        err.print(f"[red]error[/red] {e}")
        raise typer.Exit(1) from None


def _die(e: Exception) -> None:
    err.print(f"[red]error[/red] {e}")
    raise typer.Exit(1) from None


@app.command()
def company(
    ticker: str,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Resolve a ticker or name to a CIK, and show company metadata."""
    http = _client(verbose)
    try:
        ref = CompanyLookup(http).find(ticker)
        info = CompanyLookup(http).info(ref.cik)
    except SecError as e:
        _die(e)
    console.print(f"\n[bold]{info.name}[/bold]  ({', '.join(info.tickers) or ref.ticker})")
    console.print(f"  CIK          {info.cik}")
    console.print(f"  SIC          {info.sic} — {info.sic_description}")
    console.print(f"  exchanges    {', '.join(info.exchanges) or '—'}")
    console.print(f"  FY end       {info.fiscal_year_end or '—'}\n")


@app.command()
def filings(
    ticker: str,
    form: Annotated[str, typer.Option("--form", help="Exact form type.")] = "10-K",
    years: Annotated[int, typer.Option("--years")] = 5,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    refresh: Annotated[bool, typer.Option("--refresh", help="Bypass the cache.")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """List a company's filings of one form type."""
    http = _client(verbose)
    try:
        ref = CompanyLookup(http).find(ticker)
        idx = FilingIndex(http)
        found = idx.list(ref.cik, form=form, years=years, limit=limit, refresh=refresh)
    except SecError as e:
        _die(e)

    table = Table(title=f"\n{ref.name} — {form}, last {years}y", title_style="bold")
    table.add_column("Filed", style="cyan")
    table.add_column("Period")
    table.add_column("Accession")
    table.add_column("Document", style="dim")
    for f in found:
        table.add_row(
            f.filing_date, f.report_date or "—", f.accession_number, f.primary_document or "—"
        )
    console.print(table)
    if not found:
        console.print("[yellow]no filings matched[/yellow]")


@app.command()
def fetch(
    ticker: str,
    accession: Annotated[str | None, typer.Option("--accession")] = None,
    form: Annotated[str, typer.Option("--form")] = "10-K",
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Download a filing document (latest of --form if no --accession)."""
    http = _client(verbose)
    try:
        ref = CompanyLookup(http).find(ticker)
        idx = FilingIndex(http)
        candidates = idx.list(ref.cik, form=form, limit=50)
        if accession:
            match = [f for f in candidates if f.accession_number == accession]
            if not match:
                _die(SecError(f"{accession} is not a {form} for {ref.ticker}"))
            filing = match[0]
        else:
            if not candidates:
                _die(SecError(f"no {form} filings found for {ref.ticker}"))
            filing = candidates[0]
        body = idx.document(ref.cik, filing)
    except SecError as e:
        _die(e)

    console.print(f"\n[bold]{ref.name}[/bold] {filing.form} {filing.filing_date}")
    console.print(f"  accession  {filing.accession_number}")
    console.print(f"  url        {filing.document_url(ref.cik)}")
    console.print(f"  bytes      {len(body):,}")
    console.print("[dim]  (cached; re-running does not hit SEC)[/dim]\n")


@app.command()
def cache(
    clear: Annotated[bool, typer.Option("--clear", help="Delete all cached responses.")] = False,
) -> None:
    """Inspect or clear the SEC response cache."""
    settings = SecSettings.from_env()
    root = settings.cache_dir
    if clear:
        from .cache import DiskCache

        n = DiskCache(root).clear()
        console.print(f"cleared {n} cached responses from {root}")
        return
    bodies = list(root.rglob("*.body")) if root.exists() else []
    total = sum(p.stat().st_size for p in bodies)
    console.print(f"\n  {root}\n  {len(bodies)} responses, {total:,} bytes\n")


if __name__ == "__main__":
    app()
