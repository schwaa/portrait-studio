"""Small browser previews; full-resolution stills remain unchanged."""

import hashlib
import io
from functools import lru_cache

from fastapi import HTTPException
from fastapi.responses import Response
from PIL import Image, ImageOps


@lru_cache(maxsize=128)
def _thumbnail(path, modified_ns, file_size):
    with Image.open(path) as source:
        source.draft('RGB', (360, 450))
        image = ImageOps.exif_transpose(source)
        image.thumbnail((360, 450))
        mode = 'RGBA' if image.has_transparency_data else 'RGB'
        with io.BytesIO() as output:
            image.convert(mode).save(output, 'WEBP', quality=82)
            return output.getvalue()


def thumbnail_response(path):
    try:
        file = path.stat()
        content = _thumbnail(path, file.st_mtime_ns, file.st_size)
    except FileNotFoundError as error:
        raise HTTPException(404, 'Photo not available.') from error
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(422, 'Could not create a preview of this photo.') from error
    tag = f'{file.st_mtime}-{file.st_size}'
    etag = f'"{hashlib.md5(tag.encode(), usedforsecurity=False).hexdigest()}"'
    return Response(content, media_type='image/webp', headers={'ETag': etag})
