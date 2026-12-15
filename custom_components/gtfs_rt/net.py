"""HTTP helpers that never forward feed credentials to another origin."""

from __future__ import annotations

from urllib.parse import urljoin, urlsplit

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
# Headers that describe the request rather than authenticate it. Every other
# configured header (Authorization, apikey, x-api-key, custom keys) is treated
# as a credential and dropped when a redirect leaves the original origin.
_CROSS_ORIGIN_SAFE_HEADERS = frozenset({"accept", "accept-language", "user-agent"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


class RedirectError(Exception):
    """A redirect chain was invalid or too long; never includes URLs."""


def _origin(url):
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or _DEFAULT_PORTS.get(scheme)


def _keeps_credentials(old_url, new_url):
    old_scheme, old_host, old_port = _origin(old_url)
    new_scheme, new_host, new_port = _origin(new_url)
    if old_host != new_host:
        return False
    if (old_scheme, old_port) == (new_scheme, new_port):
        return True
    # Match requests: an http -> https upgrade on default ports keeps auth.
    return (old_scheme, old_port, new_scheme, new_port) == ("http", 80, "https", 443)


def get_with_safe_redirects(get, url, *, headers=None, **kwargs):
    """GET ``url`` with ``get`` (``requests.get``), following redirects manually.

    ``requests`` only strips ``Authorization`` on a cross-host redirect, so API
    keys sent as ``apikey``/``x-api-key`` or custom headers would otherwise be
    disclosed to whatever host a feed redirects to.
    """
    headers = dict(headers or {})
    for _hop in range(MAX_REDIRECTS + 1):
        response = get(url, headers=headers, allow_redirects=False, **kwargs)
        status = getattr(response, "status_code", None)
        if not isinstance(status, int) or status not in REDIRECT_STATUSES:
            return response
        location = (getattr(response, "headers", None) or {}).get("Location")
        if not location:
            return response
        next_url = urljoin(url, location)
        if urlsplit(next_url).scheme.lower() not in _DEFAULT_PORTS:
            raise RedirectError("redirect to an unsupported URL scheme")
        if not _keeps_credentials(url, next_url):
            headers = {
                key: value
                for key, value in headers.items()
                if key.lower() in _CROSS_ORIGIN_SAFE_HEADERS
            }
        # The redirect target is a complete URL; do not re-append query params.
        kwargs.pop("params", None)
        close = getattr(response, "close", None)
        if callable(close):
            close()
        url = next_url
    raise RedirectError("too many redirects")
