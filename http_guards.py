"""Request guards shared by every router."""

from fastapi import HTTPException, Request

from person_package import PackageError, read_person

MARKER_HEADER = 'X-Portrait-Studio'
MARKER_VALUE = 'person-package'


def require_marker(message):
    """Build a FastAPI dependency that rejects state-changing requests not sent by the Portrait Studio pages."""
    def dependency(request: Request):
        if request.headers.get(MARKER_HEADER) != MARKER_VALUE:
            raise HTTPException(403, message)
    return dependency


def require_multipart(request):
    if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'multipart/form-data':
        raise HTTPException(415, 'Use a multipart upload.')


def person_reader(library, *, status=404, detail='Character not available.'):
    """Return `person(person_id)` that maps a missing or invalid package to an HTTP error."""
    def person(person_id):
        try:
            return read_person(person_id, library)
        except PackageError as error:
            raise HTTPException(status, detail) from error
    return person
