"""Public Imagination Studio HTTP client shared by training, casting, and edits."""

import json
from contextlib import contextmanager
from urllib.error import HTTPError

from fastapi import HTTPException

from provider_http import TRANSPORT_ERRORS, StudioEditError, open_url, read_json
from urls import remote_key_requires_https


class StudioClient:
    def __init__(self, config, opener):
        self.config = config
        self.opener = opener

    def open(self, path, data=None, content_type=None, *, method=None):
        config = self.config
        headers = {}
        if not config.url:
            raise StudioEditError('Configure Imagination Studio first.')
        if config.auth == 'required':
            if not config.key:
                raise StudioEditError('Configure the Imagination Studio access key first.')
            if remote_key_requires_https(config.url):
                raise StudioEditError('Use HTTPS or an encrypted tunnel for a remote Studio access key.')
            headers['X-Studio-Key'] = config.key
        if content_type:
            headers['Content-Type'] = content_type
        return open_url(self.opener, config.url + path, data, headers, method)

    def get_json(self, path, *, limit=1024 * 1024, expect=dict):
        with self.open(path) as response:
            return _decode(response, limit, expect)

    def post_json(self, path, data, content_type='application/json', *, limit=1024 * 1024, expect=dict, method=None):
        with self.open(path, data, content_type, method=method) as response:
            return _decode(response, limit, expect)


def _decode(response, limit, expect):
    return read_json(response, limit=limit, expect=expect,
                     oversize='Studio returned an oversized response.',
                     invalid='Studio did not return valid JSON.',
                     unexpected='Studio did not return the expected data.')


def _http_detail(error, *, read_body):
    if not read_body:
        return None
    try:
        message = json.loads(error.read(8192)).get('error')
    except (AttributeError, ValueError, OSError):
        message = None
    if isinstance(message, str):
        return message[:400]
    return f'Imagination Studio returned HTTP {error.code}.'


@contextmanager
def studio_errors(*, not_found, rejected, unreachable, read_body=False, auth=None):
    """Translate Studio failures. `not_found` is (status, detail) or None to use the body/generic HTTP detail."""
    try:
        yield
    except HTTPError as error:
        try:
            if not_found is not None and error.code == 404:
                status, detail = not_found
                raise HTTPException(status, detail) from error
            if auth is not None and error.code in {401, 403}:
                raise HTTPException(502, auth) from error
            if read_body:
                raise HTTPException(502, _http_detail(error, read_body=True)) from error
            raise HTTPException(502, rejected) from error
        finally:
            error.close()
    except StudioEditError as error:
        raise HTTPException(502, str(error)) from error
    except TRANSPORT_ERRORS as error:
        raise HTTPException(502, unreachable) from error


@contextmanager
def training_studio_errors():
    with studio_errors(not_found=None, rejected='Imagination Studio returned an error.',
                       unreachable='Could not reach the configured Imagination Studio or read its response.',
                       read_body=True):
        yield


@contextmanager
def casting_studio_errors():
    with studio_errors(not_found=(404, 'The film or Studio casting endpoint is no longer available.'),
                       rejected='Studio rejected the transfer. Check the film before retrying.',
                       auth='Studio rejected the configured connection.',
                       unreachable='Could not reach Studio. Check the film before retrying.'):
        yield
