"""Photos of a signed page become a PDF — the format the rest of the document path works with."""

import io
import warnings
from pathlib import PurePath

import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
_MAX_SIDE = 2400  # px: a phone photo of a page stays readable, the PDF stays a few hundred KB
_MAX_PIXELS = 50_000_000  # a 48 Mp phone photo fits; a small file that unpacks into gigabytes does not
_PAGE_INCHES = 11.69  # long side of A4, so the page opens at a normal size


class UnreadableImageError(ValueError):
    """The file is called an image but cannot be opened as one, or is too large to unpack safely."""


def is_image(mime: str, filename: str) -> bool:
    """Telegram sends HEIC from an iPhone as application/octet-stream, so the extension counts too."""
    return mime.startswith("image/") or PurePath(filename).suffix.lower() in _IMAGE_EXTENSIONS


def images_to_pdf(images: list[bytes]) -> bytes:
    """One page per image, in the given order."""
    pages = [_page(content) for content in images]
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:],
                  resolution=max(pages[0].size) / _PAGE_INCHES)
    return out.getvalue()


def _page(content: bytes) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(content))  # lazy: only the header is read, pixels are not unpacked yet
            if image.width * image.height > _MAX_PIXELS:
                raise UnreadableImageError(f"{image.width}x{image.height} is too large")
            image.thumbnail((_MAX_SIDE, _MAX_SIDE))  # first, so a JPEG is decoded already scaled down
            image = ImageOps.exif_transpose(image)  # phones store rotation in EXIF, PDF would lose it
            return _on_white(image)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as e:
        raise UnreadableImageError(str(e)) from e


def _on_white(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        page = Image.new("RGB", image.size, "white")
        page.paste(image, mask=image.getchannel("A"))
        return page
    return image.convert("RGB")
