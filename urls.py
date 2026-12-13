"""Shared origin checks and the access-key transport rule."""

from urllib.parse import urlsplit

from fastapi import HTTPException

_ORIGIN_ERROR = 'Use an HTTP(S) base URL without credentials, a path, or a query.'


def validated_origin(url):
    """Return a stripped HTTP(S) origin, or '' when url is blank. Raises ValueError otherwise."""
    url = url.strip()
    if not url:
        return ''
    try:
        target = urlsplit(url)
        if (target.scheme in {'http', 'https'} and target.hostname and target.port != 0
                and target.username is None and target.password is None
                and target.path in {'', '/'} and '?' not in url and '#' not in url and '\\' not in url
                and not any(c.isspace() or ord(c) < 32 for c in url)):
            return f'{target.scheme}://{target.netloc}'
    except ValueError:
        pass
    raise ValueError(_ORIGIN_ERROR)


def normalize_url(url):
    try:
        return validated_origin(url)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def remote_key_requires_https(url):
    """True when an access key must not be sent: plain HTTP to anything but literal loopback."""
    target = urlsplit(url)
    return target.scheme != 'https' and target.hostname not in {'127.0.0.1', '::1'}
