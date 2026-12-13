"""Shared HTTP, multipart, and image checks for Imagination Studio and ComfyUI."""

import http.client
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request
from uuid import uuid4

from media import IMAGE_TYPES

MAX_IMAGE = 64 * 1024 * 1024


class StudioEditError(ValueError):
    pass


class PermanentEditError(StudioEditError):
    """A renderer response that will not succeed on retry."""


TRANSPORT_ERRORS = (OSError, http.client.HTTPException, StudioEditError)


def valid_job_id(value):
    return isinstance(value, str) and bool(value) and '/' not in value and value not in {'.', '..'}


def safe_components(value, *, empty=False):
    return isinstance(value, str) and ((empty and value == '') or all(
        piece and piece not in {'.', '..'} and '\\' not in piece and '\0' not in piece
        for piece in value.split('/')
    ))


def relative_parts(value, message):
    parts = value.split('/') if isinstance(value, str) else None
    if not parts or any(part in {'', '.', '..'} or '\\' in part for part in parts):
        raise StudioEditError(message)
    return parts


def multipart_body(parts):
    """Build a multipart body. Each part is (name, value) or (name, filename, content_type, bytes)."""
    boundary = uuid4().hex
    chunks = []
    for part in parts:
        if len(part) == 2:
            name, value = part
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        else:
            name, filename, content_type, payload = part
            chunks.append(
                (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                 f'Content-Type: {content_type}\r\n\r\n').encode())
            chunks.append(payload)
            chunks.append(b'\r\n')
    chunks.append(f'--{boundary}--\r\n'.encode())
    return boundary, b''.join(chunks)


def open_url(opener, url, data=None, headers=None, method=None, timeout=15):
    return opener.open(Request(url, data=data, headers=headers or {}, method=method), timeout=timeout)


def read_json(response, *, limit, expect, oversize, invalid, unexpected=None):
    body = response.read(limit + 1)
    if len(body) > limit:
        raise StudioEditError(oversize)
    try:
        result = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise StudioEditError(invalid) from error
    if not isinstance(result, expect):
        raise StudioEditError(unexpected or invalid)
    return result


def checked_image(response, suffix, *, type_message, size_message):
    if response.headers.get_content_type() != IMAGE_TYPES[suffix]:
        raise PermanentEditError(type_message)
    data = response.read(MAX_IMAGE + 1)
    if not data or len(data) > MAX_IMAGE:
        raise PermanentEditError(size_message)
    return suffix, data


def if_deleted(error):
    """Turn an upstream 404 for a specific job or file into a permanent failure."""
    if isinstance(error, HTTPError) and error.code == 404:
        error.close()
        raise PermanentEditError('The renderer no longer has this job.') from error
    raise error


def missing_listing(error):
    """A 404 on a queue listing means nothing to match yet, not a deleted job."""
    if isinstance(error, HTTPError) and error.code == 404:
        error.close()
        return True
    return False


def retryable(error):
    if isinstance(error, HTTPError):
        return error.code >= 500
    if isinstance(error, StudioEditError):
        return False
    return isinstance(error, (URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError))
