"""QR-code extraction and parsing for FNS receipt lookup."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import parse_qs

import zxingcpp
from PIL import Image, ImageFilter, UnidentifiedImageError

REQUIRED_QR_FIELDS: Final[frozenset[str]] = frozenset(
    {'t', 's', 'fn', 'i', 'fp', 'n'},
)

_READER_OPTIONS: Final[dict[str, Any]] = {
    'formats': zxingcpp.QRCode,
    'try_rotate': True,
    'try_downscale': True,
    'try_invert': True,
    'binarizer': zxingcpp.Binarizer.LocalAverage,
    'text_mode': zxingcpp.TextMode.Plain,
}

_ENHANCE_TARGET_PX_PER_MODULE: Final[float] = 10.0
_ENHANCE_MIN_SCALE: Final[float] = 0.25
_ENHANCE_MAX_SCALE: Final[float] = 4.0
_ENHANCE_MAX_SIDE: Final[int] = 800
_ENHANCE_DETECT_MAX_SIDE: Final[int] = 1600
_PADDING_RATIO: Final[float] = 0.15
_MIN_PADDING_MODULES: Final[int] = 4
_DEFAULT_QR_VERSION: Final[int] = 5
_MIN_QR_VERSION: Final[int] = 1
_MAX_QR_VERSION: Final[int] = 40
_QR_BASE_MODULES: Final[int] = 17
_QR_MODULES_PER_VERSION: Final[int] = 4
_MORPH_KERNEL_SMALL: Final[int] = 3
_MORPH_KERNEL_MEDIUM: Final[int] = 5
_CROP_FILTERS: Final[tuple[ImageFilter.Filter, ...]] = (
    ImageFilter.MinFilter(_MORPH_KERNEL_MEDIUM),
    ImageFilter.MinFilter(_MORPH_KERNEL_SMALL),
    ImageFilter.MaxFilter(_MORPH_KERNEL_SMALL),
)
_DETECT_FILTERS: Final[tuple[ImageFilter.Filter, ...]] = (
    ImageFilter.MinFilter(_MORPH_KERNEL_SMALL),
    ImageFilter.MinFilter(_MORPH_KERNEL_MEDIUM),
    ImageFilter.MaxFilter(_MORPH_KERNEL_SMALL),
)


class QRCodeError(ValueError):
    """Base exception for QR extraction failures.

    Carries the source image dimensions (when known) so callers can log
    them without reopening the file, e.g. to tell "photo too small" apart
    from "QR physically unreadable" when diagnosing user reports.
    """

    def __init__(
        self,
        message: str,
        *,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        super().__init__(message)
        self.width = width
        self.height = height


class QRCodeNotFoundError(QRCodeError):
    """Raised when an uploaded receipt image has no readable QR code."""


class QRCodeDecodeError(QRCodeError):
    """Raised when a QR code is unreadable or missing required FNS fields."""


@dataclass(frozen=True)
class FNSQRCode:
    """Parsed FNS QR payload."""

    raw: str
    t: str
    s: str
    fn: str
    i: str
    fp: str
    n: str

    @property
    def fiscal_key(self) -> str:
        """Return the current fiscal identifier without logging raw QR data."""
        return f'{self.fn}:{self.i}:{self.fp}:{self.n}'


def parse_fns_qr(raw_qr: str) -> FNSQRCode:
    """Parse and validate an FNS QR string."""
    raw = raw_qr.strip()
    if not raw:
        raise QRCodeDecodeError('QR string is empty')

    values = {
        key: parsed_values[0].strip()
        for key, parsed_values in parse_qs(raw, keep_blank_values=True).items()
        if parsed_values
    }
    missing = sorted(
        field for field in REQUIRED_QR_FIELDS if not values.get(field)
    )
    if missing:
        message = f'QR string is missing required fields: {", ".join(missing)}'
        raise QRCodeDecodeError(message)

    return FNSQRCode(
        raw=raw,
        t=values['t'],
        s=values['s'],
        fn=values['fn'],
        i=values['i'],
        fp=values['fp'],
        n=values['n'],
    )


def _parse_qr_version(extra: Any) -> int:
    data: Any = extra
    if isinstance(extra, str) and extra:
        try:
            data = json.loads(extra)
        except ValueError:
            return _DEFAULT_QR_VERSION
    if not isinstance(data, dict):
        return _DEFAULT_QR_VERSION
    try:
        version = int(data.get('Version', _DEFAULT_QR_VERSION))
    except (TypeError, ValueError):
        return _DEFAULT_QR_VERSION
    if _MIN_QR_VERSION <= version <= _MAX_QR_VERSION:
        return version
    return _DEFAULT_QR_VERSION


def _first_valid_fns_qr(codes: list[Any]) -> tuple[FNSQRCode | None, bool]:
    saw_valid_qr = False
    for code in codes:
        if not getattr(code, 'valid', True) or not code.text:
            continue
        saw_valid_qr = True
        try:
            return parse_fns_qr(code.text), True
        except QRCodeDecodeError:
            continue
    return None, saw_valid_qr


def _normalized_qr_crop(
    image: Image.Image,
    position: Any,
    version: int,
    scale_back: float = 1.0,
) -> Image.Image | None:
    points = (
        position.top_left,
        position.top_right,
        position.bottom_right,
        position.bottom_left,
    )
    xs = [point.x * scale_back for point in points]
    ys = [point.y * scale_back for point in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    side = max(max_x - min_x, max_y - min_y)
    if side <= 0:
        return None

    modules = _QR_BASE_MODULES + _QR_MODULES_PER_VERSION * version
    module_px = side / modules
    padding = max(_MIN_PADDING_MODULES * module_px, _PADDING_RATIO * side)
    left = max(0, int(min_x - padding))
    top = max(0, int(min_y - padding))
    right = min(image.width, int(max_x + padding) + 1)
    bottom = min(image.height, int(max_y + padding) + 1)
    crop_w = right - left
    crop_h = bottom - top
    if crop_w <= 0 or crop_h <= 0:
        return None

    scale = min(
        _ENHANCE_MAX_SCALE,
        max(_ENHANCE_MIN_SCALE, _ENHANCE_TARGET_PX_PER_MODULE / module_px),
    )
    longest = max(crop_w, crop_h)
    if longest * scale > _ENHANCE_MAX_SIDE:
        scale = _ENHANCE_MAX_SIDE / longest

    crop = image.crop((left, top, right, bottom)).convert('L')
    target_w = max(1, round(crop_w * scale))
    target_h = max(1, round(crop_h * scale))
    if target_w == crop_w and target_h == crop_h:
        return crop
    return crop.resize((target_w, target_h), Image.Resampling.BILINEAR)


def _decode_crop_variants(
    image: Image.Image,
    detection: Any,
    scale_back: float = 1.0,
) -> FNSQRCode | None:
    version = _parse_qr_version(getattr(detection, 'extra', None))
    normalized = _normalized_qr_crop(
        image,
        detection.position,
        version,
        scale_back=scale_back,
    )
    if normalized is None:
        return None
    for morph_filter in _CROP_FILTERS:
        codes = zxingcpp.read_barcodes(
            normalized.filter(morph_filter),
            **_READER_OPTIONS,
        )
        parsed, _ = _first_valid_fns_qr(codes)
        if parsed is not None:
            return parsed
    return None


def _extract_with_morphology(
    image: Image.Image,
    raw_codes: list[Any],
) -> FNSQRCode | None:
    for code in raw_codes:
        if not code.valid and code.position is not None:
            parsed = _decode_crop_variants(image, code)
            if parsed is not None:
                return parsed

    longest = max(image.width, image.height)
    if longest > _ENHANCE_DETECT_MAX_SIDE:
        detect_scale = _ENHANCE_DETECT_MAX_SIDE / longest
        detect_base = image.resize(
            (
                max(1, round(image.width * detect_scale)),
                max(1, round(image.height * detect_scale)),
            ),
            Image.Resampling.BILINEAR,
        ).convert('L')
        scale_back = 1.0 / detect_scale
    else:
        detect_base = image.convert('L')
        scale_back = 1.0

    for morph_filter in _DETECT_FILTERS:
        codes = zxingcpp.read_barcodes(
            detect_base.filter(morph_filter),
            **_READER_OPTIONS,
            return_errors=True,
        )
        parsed, _ = _first_valid_fns_qr(codes)
        if parsed is not None:
            return parsed
        for code in codes:
            if not code.valid and code.position is not None:
                parsed = _decode_crop_variants(
                    image,
                    code,
                    scale_back=scale_back,
                )
                if parsed is not None:
                    return parsed
    return None


class QRCodeExtractor:
    """Extract FNS QR data from receipt images using zxing-cpp.

    Mirrors the reader options used by the browser camera-scan worker
    (``static/js/pages/receipt-qr-worker.js``), so a photo uploaded via the
    "Файл" tab gets the same rotation/inversion/downscale robustness as a
    live camera scan (see ADR-0011).
    """

    def extract(self, image_file: Any) -> FNSQRCode:
        """Read the first valid QR code from an uploaded/persisted image."""
        width: int | None = None
        height: int | None = None
        try:
            if hasattr(image_file, 'seek'):
                image_file.seek(0)
            with Image.open(image_file) as image:
                width, height = image.size
                raw_codes = zxingcpp.read_barcodes(
                    image,
                    **_READER_OPTIONS,
                    return_errors=True,
                )
                parsed, saw_valid_qr = _first_valid_fns_qr(raw_codes)
                if parsed is not None:
                    return parsed
                enhanced = _extract_with_morphology(image, raw_codes)
                if enhanced is not None:
                    return enhanced
        except (OSError, UnidentifiedImageError) as exc:
            raise QRCodeDecodeError(
                'Receipt image cannot be opened',
                width=width,
                height=height,
            ) from exc

        if saw_valid_qr:
            raise QRCodeDecodeError(
                'Receipt QR code is not an FNS QR',
                width=width,
                height=height,
            )

        raise QRCodeNotFoundError(
            'Receipt image has no QR code',
            width=width,
            height=height,
        )


__all__ = [
    'FNSQRCode',
    'QRCodeDecodeError',
    'QRCodeError',
    'QRCodeExtractor',
    'QRCodeNotFoundError',
    'parse_fns_qr',
]
