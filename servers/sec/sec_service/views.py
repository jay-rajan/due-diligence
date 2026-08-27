"""REST façade. Deliberately thin -- it exists to be compared with the MCP one.

Same service layer, same data, different contract:

    GET /api/filings/?ticker=MSFT&form=10-K     you read a URL scheme from docs
    POST /mcp  {"method":"tools/list"}          a model discovers tools at runtime
"""

from __future__ import annotations

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .http import SecError, SecNotFound
from .service import get_service
from .settings_sec import ConfigError


def _error(exc: Exception, status: int) -> JsonResponse:
    return JsonResponse({"error": type(exc).__name__, "detail": str(exc)}, status=status)


def _guard(fn):
    def wrapper(request, *a, **kw):
        try:
            return fn(request, *a, **kw)
        except SecNotFound as e:
            return _error(e, 404)
        except LookupError as e:
            return _error(e, 404)
        except ConfigError as e:
            return _error(e, 500)
        except SecError as e:
            return _error(e, 502)  # upstream failed, not us

    wrapper.__name__ = fn.__name__
    return wrapper


@require_GET
def health(request):
    return JsonResponse({"status": "ok"})


@require_GET
@_guard
def company(request):
    ticker = request.GET.get("ticker", "")
    if not ticker:
        return JsonResponse({"error": "ticker is required"}, status=400)
    return JsonResponse(get_service().find_company(ticker))


@require_GET
@_guard
def filing(request):
    """One filing's metadata. Mirrors the get_filing MCP tool."""
    ticker = request.GET.get("ticker", "")
    accession = request.GET.get("accession", "")
    if not (ticker and accession):
        return JsonResponse({"error": "ticker and accession are required"}, status=400)
    return JsonResponse(get_service().get_filing(ticker, accession))


@require_GET
@_guard
def filing_toc(request):
    """Mirrors the get_filing_toc MCP tool."""
    ticker, accession = request.GET.get("ticker", ""), request.GET.get("accession", "")
    if not (ticker and accession):
        return JsonResponse({"error": "ticker and accession are required"}, status=400)
    return JsonResponse(get_service().get_filing_toc(ticker, accession))


@require_GET
@_guard
def filing_section(request):
    """Mirrors the get_filing_section MCP tool."""
    ticker = request.GET.get("ticker", "")
    accession = request.GET.get("accession", "")
    anchor = request.GET.get("anchor", "")
    if not (ticker and accession and anchor):
        return JsonResponse({"error": "ticker, accession and anchor are required"}, status=400)
    return JsonResponse(
        get_service().get_filing_section(
            ticker, accession, anchor, int(request.GET.get("max_tokens", 30_000))
        )
    )


@require_GET
@_guard
def company_facts(request):
    """Mirrors the get_company_facts MCP tool."""
    ticker = request.GET.get("ticker", "")
    if not ticker:
        return JsonResponse({"error": "ticker is required"}, status=400)
    return JsonResponse(get_service().get_company_facts(ticker, int(request.GET.get("years", 5))))


@require_GET
@_guard
def metric_history(request):
    """Mirrors the get_metric_history MCP tool."""
    ticker, metric = request.GET.get("ticker", ""), request.GET.get("metric", "")
    if not (ticker and metric):
        return JsonResponse({"error": "ticker and metric are required"}, status=400)
    return JsonResponse(
        get_service().get_metric_history(ticker, metric, int(request.GET.get("years", 5)))
    )


@require_GET
@_guard
def filings(request):
    ticker = request.GET.get("ticker", "")
    if not ticker:
        return JsonResponse({"error": "ticker is required"}, status=400)
    return JsonResponse(
        get_service().list_filings(
            ticker,
            form=request.GET.get("form", "10-K"),
            years=int(request.GET.get("years", 5)),
            limit=int(request.GET.get("limit", 20)),
        )
    )
