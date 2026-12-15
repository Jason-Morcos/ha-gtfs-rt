"""HTTP helpers that never forward feed credentials to another origin."""

from __future__ import annotations

from urllib.parse import urljoin, urlsplit

from urllib3.util import parse_url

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
    """Return the origin requests will connect to, or None when it is unclear.

    requests connects using urllib3's parser, which disagrees with the stdlib
    on inputs such as ``https://evil.example\\@good.example/``. Treat any
    disagreement (and any backslash) as an unknown origin.
    """
    if "\\" in url:
        return None
    try:
        parsed = parse_url(url)
        parts = urlsplit(url)
        stdlib_port = parts.port
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    host = (parsed.host or "").lower().strip("[]")
    if not host or host != (parts.hostname or "").lower() or scheme != parts.scheme.lower():
        return None
    port = parsed.port or _DEFAULT_PORTS.get(scheme)
    if port != (stdlib_port or _DEFAULT_PORTS.get(scheme)):
        return None
    return scheme, host, port


def _keeps_credentials(old_url, new_url):
    old_origin = _origin(old_url)
    new_origin = _origin(new_url)
    if old_origin is None or new_origin is None:
        return False
    old_scheme, old_host, old_port = old_origin
    new_scheme, new_host, new_port = new_origin
    if old_host != new_host:
        return False
    if (old_scheme, old_port) == (new_scheme, new_port):
        return True
    # Match requests: an http -> https upgrade on default ports keeps auth.
    return (old_scheme, old_port, new_scheme, new_port) == ("http", 80, "https", 443)


def _redirect_target(response):
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not location:
        return None
    # Like requests: HTTP headers arrive latin-1 decoded; servers send UTF-8.
    try:
        return location.encode("latin1").decode("utf8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return location


def _response_cookies(response):
    cookies = getattr(response, "cookies", None)
    try:
        return {str(name): str(value) for name, value in dict(cookies or {}).items()}
    except (TypeError, ValueError):
        return {}


def get_with_safe_redirects(get, url, *, headers=None, **kwargs):
    """GET ``url`` with ``get`` (``requests.get``), following redirects manually.

    ``requests`` only strips ``Authorization`` on a cross-host redirect, so API
    keys sent as ``apikey``/``x-api-key`` or custom headers would otherwise be
    disclosed to whatever host a feed redirects to. Cookies set during the
    chain are replayed only while the redirect stays on the original origin.
    """
    headers = dict(headers or {})
    cookies = {}
    for _hop in range(MAX_REDIRECTS + 1):
        if cookies:
            kwargs["cookies"] = dict(cookies)
        else:
            kwargs.pop("cookies", None)
        response = get(url, headers=headers, allow_redirects=False, **kwargs)
        status = getattr(response, "status_code", None)
        if not isinstance(status, int) or status not in REDIRECT_STATUSES:
            return response
        location = _redirect_target(response)
        if not location:
            return response
        next_url = urljoin(url, location)
        if urlsplit(next_url).scheme.lower() not in _DEFAULT_PORTS:
            raise RedirectError("redirect to an unsupported URL scheme")
        if _keeps_credentials(url, next_url):
            cookies.update(_response_cookies(response))
        else:
            headers = {
                key: value
                for key, value in headers.items()
                if key.lower() in _CROSS_ORIGIN_SAFE_HEADERS
            }
            cookies = {}
        # The redirect target is a complete URL; do not re-append query params.
        kwargs.pop("params", None)
        close = getattr(response, "close", None)
        if callable(close):
            close()
        url = next_url
    raise RedirectError("too many redirects")
