"""One client error shape: `detail` is always a short string."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

MAX_DETAIL = 200
VALIDATION_ERROR_SCHEMA = {
    'type': 'object',
    'required': ['detail'],
    'properties': {
        'detail': {'type': 'string', 'maxLength': MAX_DETAIL},
        'errors': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['loc', 'msg'],
                'properties': {
                    'loc': {'type': 'array', 'items': {'type': ['string', 'integer']}},
                    'msg': {'type': 'string'},
                },
            },
        },
    },
}


def summarize(raw_errors) -> tuple[str, list[dict]]:
    """Build the short `detail` and the `errors` list. Never copies the offending input."""
    errors = [{'loc': list(item['loc']), 'msg': item['msg']} for item in raw_errors]
    if not errors:
        return 'Invalid request.', errors
    first = errors[0]
    if first['msg'].startswith('JSON decode error'):
        return 'The request body is not valid JSON.', errors
    where = '.'.join(str(part) for part in first['loc'] if part != 'body')
    detail = f"{where}: {first['msg']}" if where else first['msg']
    return detail[:MAX_DETAIL], errors


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        detail, errors = summarize(error.errors())
        return JSONResponse({'detail': detail, 'errors': errors}, status_code=422)


def install_served_schema(app: FastAPI, *, authenticated: bool) -> None:
    """Make the generated OpenAPI document describe the error shape and auth the app really uses."""
    generate = app.openapi

    def openapi():
        if app.openapi_schema is None:
            schema = generate()
            schema['components']['schemas']['HTTPValidationError'] = VALIDATION_ERROR_SCHEMA
            if authenticated:
                schema['components']['securitySchemes'] = {'bearer': {'type': 'http', 'scheme': 'bearer'}}
                schema['security'] = [{'bearer': []}]
        return app.openapi_schema

    app.openapi = openapi
