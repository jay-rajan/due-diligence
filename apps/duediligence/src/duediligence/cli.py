"""Command-line entry point."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import ConfigError, Settings
from .mcp import McpError
from .questions import QuestionLoadError, load_questions
from .workflow import AnalysisRequest, StepPending, Workflow

app = typer.Typer(
    name="duediligence",
    help="Public-company due diligence over SEC filings.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err = Console(stderr=True)


def _fail(message: str) -> NoReturn:
    err.print(f"[red]error[/red] {message}")
    raise typer.Exit(1)


@app.callback()
def _root(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Log each step.")] = False,
) -> None:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(levelname)-7s %(name)s: %(message)s",
    )


@app.command()
def version() -> None:
    """Print the version."""
    console.print(f"duediligence {__version__}")


@app.command()
def analyze(
    ticker: Annotated[str, typer.Argument(help="Stock ticker, e.g. MSFT.")],
    questions: Annotated[
        Path | None, typer.Option("--questions", "-q", help="YAML question set.")
    ] = None,
    years: Annotated[int, typer.Option("--years", help="Years of history.")] = 5,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Report path.")] = None,
    model: Annotated[str | None, typer.Option("--model", help="Override the LLM model.")] = None,
    refresh_cache: Annotated[
        bool, typer.Option("--refresh-cache", help="Ignore cached SEC responses.")
    ] = False,
    plan_only: Annotated[bool, typer.Option("--plan", help="Show the pipeline and exit.")] = False,
    mcp_endpoint: Annotated[
        str | None,
        typer.Option("--mcp-endpoint", help="MCP server URL. Default http://localhost:8080."),
    ] = None,
    mcp_trace: Annotated[
        bool, typer.Option("--mcp-trace", help="Print MCP protocol traffic.")
    ] = False,
    llm_trace: Annotated[
        bool, typer.Option("--llm-trace", help="Print LLM prompts, usage and replies.")
    ] = False,
) -> None:
    """Analyse a company against a set of investment questions."""
    ticker = ticker.upper()

    try:
        settings = Settings.from_env()
    except ConfigError as e:
        _fail(str(e))

    try:
        qs = load_questions(questions)
    except QuestionLoadError as e:
        _fail(str(e))

    request = AnalysisRequest(
        ticker=ticker,
        years=years,
        questions_path=questions,
        output_path=output,
        model=model,
        refresh_cache=refresh_cache,
        mcp_endpoint=mcp_endpoint,
        mcp_trace=mcp_trace,
        llm_trace=llm_trace,
    )
    wf = Workflow(request, settings, qs)

    _print_header(request, qs, settings)
    _print_plan(wf)

    if plan_only:
        return

    try:
        with wf.mcp:  # one MCP session for the whole run
            _warn_unreachable(wf)
            wf.run()
    except StepPending as e:
        # Progress FIRST, then why we stopped. The stop message went to stderr
        # while progress went to stdout, and the different buffering printed
        # them in the opposite order to the one things happened in.
        _report_progress(wf)
        console.print(f"\n[yellow]stopped[/yellow] {e}")
        raise typer.Exit(2) from None
    except McpError as e:
        _fail(str(e))


def _warn_unreachable(wf: Workflow) -> None:
    """Say which configured servers are missing, BEFORE the work starts.

    A run that quietly lost a data source still produces a report, and the
    reader has no way to tell it was working with less than intended.
    """
    router = wf.mcp
    if not hasattr(router, "unreachable"):
        return
    try:
        tools = router.list_tools()
    except McpError as e:
        _fail(str(e))
    missing = getattr(router, "unreachable", {})
    if missing:
        for name, why in missing.items():
            endpoint = getattr(router, "endpoints", {}).get(name, "?")
            err.print(
                f"[yellow]warning[/yellow] MCP server [bold]{name}[/bold] "
                f"({endpoint}) is unreachable — continuing without its tools."
            )
            err.print(f"          [dim]{why}[/dim]")
    available = sorted({n.split(".", 1)[0] for n in tools})
    console.print(f"[dim]servers:[/dim]  {', '.join(available)} · {len(tools)} tools")


def _report_progress(wf: Workflow) -> None:
    """What the completed steps actually produced, so a partial run is still
    informative rather than just an error."""
    st = wf.state
    if st.company:
        console.print(f"\n[green]resolved[/green] {st.company.name}  CIK {st.company.cik}")
    if st.filings:
        console.print(f"[green]filings[/green]  {len(st.filings)} 10-K filings")
        for f in st.filings[:5]:
            console.print(f"  {f.filing_date}  {f.accession_number}")
    if st.tocs:
        total = sum(len(v) for v in st.tocs.values())
        console.print(f"[green]sections[/green] {total} across {len(st.tocs)} filings")
    if st.results:
        console.print()
        for r in st.results:
            mark = "[red]![/red]" if r.error else f"[dim]{r.confidence}[/dim]"
            console.print(f"[bold]{r.id}[/bold] {mark}  {r.conclusion[:150] or r.error}")
            bits = [
                f"{len(r.evidence)} cited",
                f"{len(r.counter_evidence)} counter",
                f"{len(r.unanswered)} open",
            ]
            console.print(f"  [dim]{' · '.join(bits)}[/dim]")
            if r.rejected_citations:
                # Loud on purpose: the model claimed sources it could not back.
                console.print(
                    f"  [red]{r.rejected_citations} citation(s) rejected as "
                    f"unverifiable[/red]"
                )
    if st.financials:
        fin = st.financials
        ok = [s for s in fin.series if s.available]
        console.print(
            f"[green]metrics[/green]  {len(ok)}/{len(fin.series)} available, "
            f"FY{fin.fiscal_years[0]}-FY{fin.fiscal_years[-1]}"
            if fin.fiscal_years
            else "[yellow]metrics[/yellow] none available"
        )
        for s in ok[:4]:
            last = s.points[-1]
            console.print(f"  {s.metric:24} FY{last.fiscal_year}  {last.value / 1e9:>8,.1f}B")


def _print_header(request: AnalysisRequest, qs: list, settings: Settings) -> None:
    src = request.questions_path or "questions/default.yaml (bundled)"
    console.print(f"\n[bold]DueDiligence[/bold] {request.ticker}  ·  {request.years}y")
    console.print(f"[dim]questions:[/dim] {len(qs)} from {src}")
    console.print(f"[dim]model:[/dim]     {request.model or settings.llm_model}")
    console.print(f"[dim]cache:[/dim]     {settings.cache_dir}")
    console.print()
    for i, q in enumerate(qs, 1):
        console.print(f"  [cyan]{i}.[/cyan] [bold]{q.id}[/bold]  {q.question}")


def _print_plan(wf: Workflow) -> None:
    table = Table(
        title="\nPipeline (deterministic; the LLM does not control it)",
        title_style="bold",
        show_lines=False,
    )
    table.add_column("#", style="dim", width=3)
    table.add_column("Step")
    table.add_column("Detail", style="dim")
    table.add_column("Status")
    for i, (step, ready) in enumerate(wf.plan(), 1):
        status = "[green]ready[/green]" if ready else f"[yellow]milestone {step.milestone}[/yellow]"
        table.add_row(str(i), step.name, step.detail, status)
    console.print(table)


if __name__ == "__main__":
    app()
