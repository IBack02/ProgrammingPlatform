import secrets

from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_safe


def map_csp(nonce):
    """Maps-specific policy for this public page only; platform policy is unchanged.

    Nonces propagate to Maps' dynamically created scripts/styles. The Maps API
    requires worker blobs and eval for its renderer; no inline script is allowed.
    https://developers.google.com/maps/documentation/javascript/content-security-policy
    """
    return "; ".join([
        "default-src 'self'",
        "base-uri 'self'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "form-action 'none'",
        f"script-src 'nonce-{nonce}' 'strict-dynamic' 'self' https://maps.googleapis.com https://maps.gstatic.com 'unsafe-eval'",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com https://*.google.com https://*.googleusercontent.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "connect-src 'self' https://*.googleapis.com https://*.google.com https://*.gstatic.com data: blob:",
        "worker-src 'self' blob:",
        "frame-src https://*.google.com",
    ])


@require_safe
def index(request):
    nonce = secrets.token_urlsafe(24)
    key = settings.KYZYLORDA_GOOGLE_MAPS_API_KEY
    config = {
        "apiKey": key,
        "mapId": settings.KYZYLORDA_GOOGLE_MAPS_MAP_ID,
        "provider": settings.KYZYLORDA_MAP_PROVIDER if key else "local",
    }
    # Do not run learning-platform context processors or read user/session data.
    html = render_to_string("city_twin/index.html", {"twin_config": config, "csp_nonce": nonce})
    response = HttpResponse(html)
    response["Content-Security-Policy"] = map_csp(nonce)
    response["Cache-Control"] = "no-store"
    return response
