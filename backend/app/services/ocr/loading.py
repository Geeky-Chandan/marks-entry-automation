"""Turn uploaded files into page images.

Every upload (photo, scan, screenshot or PDF) becomes a list of RGB pages in
reading order. The rest of the engine only ever sees numpy arrays, so the
format quirks are handled here once:

* the file type is decided from the bytes (magic numbers), not only from the
  file name, because phones and messaging apps rename files freely;
* photos are turned upright with their EXIF orientation tag - phones store the
  pixels sideways and only *say* how to rotate them;
* transparency (screenshots) is flattened onto white, not black;
* PDFs are rasterised page by page at about 200 dpi with PyMuPDF.

Limits (20 MB per file, 10 pages in total) protect the server: a single
request must not be able to tie up the CPU for minutes.
"""
from __future__ import annotations

import io
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import List, Sequence, Tuple

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import SheetReadError

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 10
PDF_DPI = 200

IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "TIFF", "MPO"}
SUPPORTED_TEXT = "a photo (JPG, PNG, WEBP, BMP, TIFF) or a PDF"


@dataclass
class SourcePage:
    """One page as uploaded, before any geometric correction."""
    image: np.ndarray          # RGB uint8, full resolution, upright per EXIF
    file_index: int            # position of the file in the upload
    file_name: str
    page_in_file: int          # 0-based page number inside that file


def _looks_like_pdf(data: bytes) -> bool:
    # The header may be preceded by a little junk; readers accept up to 1 KB.
    return b"%PDF-" in data[:1024]


def _looks_like_heic(data: bytes) -> bool:
    return data[4:12] in (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypmif1", b"ftypmsf1")


def _to_rgb(img: Image.Image) -> np.ndarray:
    """Any Pillow mode -> RGB array; transparent areas become white paper."""
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(white, rgba)
    elif img.mode in ("I;16", "I;16B", "I;16L", "I"):
        # 16-bit greyscale scans: scale to 8 bits instead of clipping to white.
        arr = np.asarray(img, dtype=np.float32)
        top = float(arr.max()) or 1.0
        return np.repeat((arr * (255.0 / top)).astype(np.uint8)[..., None], 3, axis=2)
    return np.asarray(img.convert("RGB"))


def _load_image(data: bytes, name: str, file_index: int, max_side: int) -> List[SourcePage]:
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(data))
        img_format = img.format
        if img_format not in IMAGE_FORMATS:
            raise SheetReadError(
                f"'{name}' is a {img_format or 'unknown'} image. Upload {SUPPORTED_TEXT}.")
        jpeg = img_format in ("JPEG", "MPO")
        # Very large pictures are refused (memory) - except JPEGs up to Pillow's
        # hard limit: the decoder can shrink those while reading (a 108 MP
        # phone photo then costs no more than a normal one).
        if not jpeg and any(issubclass(w.category, Image.DecompressionBombWarning)
                            for w in caught):
            raise Image.DecompressionBombWarning(f"{img.size} pixels")
        frames = []
        for frame_no in range(getattr(img, "n_frames", 1)):
            img.seek(frame_no)
            frame = img
            if jpeg:
                # Let the JPEG decoder skip detail we would throw away anyway
                # (it only ever reduces by powers of two, never below the target).
                scale = max_side / max(frame.size)
                if scale < 0.5:
                    frame.draft("RGB", (int(frame.size[0] * scale) + 1,
                                        int(frame.size[1] * scale) + 1))
            frame = ImageOps.exif_transpose(frame)
            frames.append(_to_rgb(frame))
            if img_format in ("JPEG", "PNG", "WEBP", "BMP", "MPO"):
                break          # animated / multi-picture extras are not pages
    except SheetReadError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise SheetReadError(f"'{name}' has too many pixels to process. "
                             "Take the photo at a normal camera resolution.") from None
    except UnidentifiedImageError:
        raise SheetReadError(f"'{name}' is not a supported file. Upload {SUPPORTED_TEXT}.") from None
    except (OSError, SyntaxError, ValueError) as exc:
        raise SheetReadError(f"'{name}' could not be opened as an image ({exc.__class__.__name__}). "
                             "It may be damaged; take the photo again or export it as JPG.") from None
    return [SourcePage(image=f, file_index=file_index, file_name=name, page_in_file=i)
            for i, f in enumerate(frames)]


def _load_pdf(data: bytes, name: str, file_index: int, max_side: int,
              pages_left: int) -> List[SourcePage]:
    import pymupdf  # imported lazily: only PDF uploads pay for it

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001 - PyMuPDF raises several unrelated types
        raise SheetReadError(f"'{name}' could not be opened as a PDF. "
                             "It may be damaged; scan or export it again.") from None
    with doc:
        if doc.needs_pass:
            raise SheetReadError(f"'{name}' is password protected. "
                                 "Save an unprotected copy and upload that.")
        if doc.page_count == 0:
            raise SheetReadError(f"'{name}' has no pages.")
        if doc.page_count > pages_left:
            raise SheetReadError(
                f"'{name}' has {doc.page_count} pages; at most {MAX_PAGES} pages can be read "
                "in one upload. Split the PDF and upload it in parts.")
        pages = []
        for number, page in enumerate(doc):
            rect = page.rect
            # ~200 dpi, but never render more pixels than the engine will keep.
            zoom = min(PDF_DPI / 72.0, max_side / max(rect.width, rect.height, 1.0))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False,
                                  colorspace=pymupdf.csRGB)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            pages.append(SourcePage(image=arr[..., :3].copy(), file_index=file_index,
                                    file_name=name, page_in_file=number))
        return pages


def load_files(files: Sequence[Tuple[str, bytes]], max_side: int = 2200,
               max_pages: int = MAX_PAGES) -> List[SourcePage]:
    """All pages of all files, in upload order. Raises SheetReadError with a
    message a teacher can act on for anything unusable."""
    if not files:
        raise SheetReadError("No file was uploaded. Choose a photo or PDF of the mark sheet.")
    pages: List[SourcePage] = []
    for index, (name, data) in enumerate(files):
        name = Path(name or f"file {index + 1}").name
        if not data:
            raise SheetReadError(f"'{name}' is empty. Choose the photo or PDF again.")
        if len(data) > MAX_FILE_BYTES:
            raise SheetReadError(
                f"'{name}' is {len(data) / 1048576:.1f} MB; each file can be at most "
                f"{MAX_FILE_BYTES // 1048576} MB. Lower the photo resolution or split the PDF.")
        suffix = Path(name).suffix.lower()
        if _looks_like_pdf(data):
            new = _load_pdf(data, name, index, max_side, max_pages - len(pages))
        elif _looks_like_heic(data) or suffix in (".heic", ".heif"):
            raise SheetReadError(
                f"'{name}' is an iPhone HEIC photo, which cannot be read here. Set the camera "
                "format to 'Most Compatible' or share the photo as JPG.")
        else:
            # Pillow identifies the format from the bytes, so a photo with a
            # wrong or missing extension still loads; anything else is refused.
            new = _load_image(data, name, index, max_side)
        pages.extend(new)
        if len(pages) > max_pages:
            raise SheetReadError(
                f"The upload has more than {max_pages} pages in total; at most {max_pages} "
                "can be read at once. Upload the rest separately.")
    return pages
