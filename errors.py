"""One client error shape: `detail` is always a short string."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

MAX_DETAIL = 200


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        # Drop the echoed input: it can be a large or sensitive request body.
        errors = [{'loc': list(item['loc']), 'msg': item['msg']} for item in error.errors()]
        first = errors[0] if errors else {'loc': [], 'msg': 'Invalid request.'}
        where = '.'.join(str(part) for part in first['loc'] if part != 'body')
        detail = f"{where}: {first['msg']}" if where else first['msg']
        return JSONResponse({'detail': detail[:MAX_DETAIL], 'errors': errors}, status_code=422)
