"""Characterizing tests for QRCodeExtractor (ADR-0011).

Fixtures are generated with zxing-cpp's own encoder, so the same package
both writes and reads the QR codes under test: no committed binary images,
no extra dev dependency.
"""

from __future__ import annotations

import io

import numpy as np
import zxingcpp
from django.test import SimpleTestCase
from PIL import Image

from hasta_la_vista_money.receipts.services.fns_qr import (
    QRCodeDecodeError,
    QRCodeExtractor,
    QRCodeNotFoundError,
)

_FNS_QR_TEXT = (
    't=20260101T1200&s=1234.56&fn=9999999999999999&i=12345&fp=1234567890&n=1'
)
_LUMA_MIDPOINT = 128


def _qr_jpeg_bytes(text: str, *, rotate_degrees: int = 0) -> io.BytesIO:
    """Encode ``text`` as a QR code and return it as JPEG bytes.

    Mirrors a phone photo: an RGB JPEG, optionally pixel-rotated the way a
    camera photo taken in portrait orientation would be.
    """
    barcode = zxingcpp.create_barcode(text, zxingcpp.QRCode)
    bitmap = zxingcpp.write_barcode_to_image(barcode, scale=6)
    image = Image.fromarray(np.array(bitmap), mode='L').convert('RGB')
    if rotate_degrees:
        image = image.rotate(rotate_degrees, expand=True)

    buffer = io.BytesIO()
    image.save(buffer, format='JPEG')
    buffer.seek(0)
    buffer.name = 'receipt.jpg'
    return buffer


def _degraded_thermal_qr_jpeg(
    text: str,
    *,
    module_px: int = 7,
    dot_px: int = 3,
    dark: int = 75,
    light: int = 215,
) -> io.BytesIO:
    """Render a QR with thin/bleeding thermal dots that raw zxing misses."""
    barcode = zxingcpp.create_barcode(text, zxingcpp.QRCode)
    matrix = np.array(zxingcpp.write_barcode_to_image(barcode, scale=1))
    modules = matrix.shape[0]
    quiet = 4
    side = (modules + quiet * 2) * module_px
    canvas = np.full((side, side), light, dtype=np.uint8)
    offset = (module_px - dot_px) // 2
    for my in range(modules):
        for mx in range(modules):
            if matrix[my, mx] >= _LUMA_MIDPOINT:
                continue
            y0 = max(0, (my + quiet) * module_px + offset)
            x0 = max(0, (mx + quiet) * module_px + offset)
            y1 = min(side, y0 + dot_px)
            x1 = min(side, x0 + dot_px)
            canvas[y0:y1, x0:x1] = dark
    image = Image.fromarray(canvas, mode='L').convert('RGB')
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=95)
    buffer.seek(0)
    buffer.name = 'thermal.jpg'
    return buffer


def _blank_jpeg_bytes(width: int = 200, height: int = 120) -> io.BytesIO:
    image = Image.new('RGB', (width, height), color='white')
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG')
    buffer.seek(0)
    buffer.name = 'blank.jpg'
    return buffer


class QRCodeExtractorTests(SimpleTestCase):
    """extract() is the only surface these tests cross."""

    def setUp(self) -> None:
        self.extractor = QRCodeExtractor()

    def test_extracts_fns_qr_from_upright_photo(self) -> None:
        image_file = _qr_jpeg_bytes(_FNS_QR_TEXT)

        result = self.extractor.extract(image_file)

        self.assertEqual(result.fn, '9999999999999999')
        self.assertEqual(result.i, '12345')
        self.assertEqual(result.fp, '1234567890')
        self.assertEqual(result.n, '1')

    def test_extracts_fns_qr_rotated_90_degrees(self) -> None:
        image_file = _qr_jpeg_bytes(_FNS_QR_TEXT, rotate_degrees=90)

        result = self.extractor.extract(image_file)

        self.assertEqual(result.raw, _FNS_QR_TEXT)

    def test_extracts_fns_qr_rotated_180_degrees(self) -> None:
        image_file = _qr_jpeg_bytes(_FNS_QR_TEXT, rotate_degrees=180)

        result = self.extractor.extract(image_file)

        self.assertEqual(result.raw, _FNS_QR_TEXT)

    def test_extracts_fns_qr_rotated_270_degrees(self) -> None:
        image_file = _qr_jpeg_bytes(_FNS_QR_TEXT, rotate_degrees=270)

        result = self.extractor.extract(image_file)

        self.assertEqual(result.raw, _FNS_QR_TEXT)

    def test_raises_not_found_with_dimensions_when_no_qr_present(
        self,
    ) -> None:
        image_file = _blank_jpeg_bytes(width=200, height=120)

        with self.assertRaises(QRCodeNotFoundError) as ctx:
            self.extractor.extract(image_file)

        self.assertEqual(ctx.exception.width, 200)
        self.assertEqual(ctx.exception.height, 120)

    def test_raises_decode_error_for_non_fns_qr(self) -> None:
        image_file = _qr_jpeg_bytes('https://example.com/not-a-receipt')

        with self.assertRaises(QRCodeDecodeError):
            self.extractor.extract(image_file)

    def test_raises_decode_error_for_unopenable_file(self) -> None:
        image_file = io.BytesIO(b'not an image')

        with self.assertRaises(QRCodeDecodeError) as ctx:
            self.extractor.extract(image_file)

        self.assertIsNone(ctx.exception.width)
        self.assertIsNone(ctx.exception.height)

    def test_extracts_faded_thin_dot_thermal_qr(self) -> None:
        image_file = _degraded_thermal_qr_jpeg(
            _FNS_QR_TEXT,
            module_px=7,
            dot_px=3,
        )
        with Image.open(image_file) as raw_image:
            raw = zxingcpp.read_barcodes(
                raw_image,
                formats=zxingcpp.BarcodeFormats(zxingcpp.QRCode),
                try_rotate=True,
                try_downscale=True,
                try_invert=True,
                binarizer=zxingcpp.Binarizer.LocalAverage,
                text_mode=zxingcpp.TextMode.Plain,
            )
        self.assertEqual(raw, [])

        result = self.extractor.extract(image_file)

        self.assertEqual(result.raw, _FNS_QR_TEXT)

    def test_extracts_over_inked_thermal_qr(self) -> None:
        image_file = _degraded_thermal_qr_jpeg(
            _FNS_QR_TEXT,
            module_px=7,
            dot_px=13,
            dark=20,
            light=230,
        )
        with Image.open(image_file) as raw_image:
            raw = zxingcpp.read_barcodes(
                raw_image,
                formats=zxingcpp.BarcodeFormats(zxingcpp.QRCode),
                try_rotate=True,
                try_downscale=True,
                try_invert=True,
                binarizer=zxingcpp.Binarizer.LocalAverage,
                text_mode=zxingcpp.TextMode.Plain,
            )
        self.assertEqual(raw, [])

        result = self.extractor.extract(image_file)

        self.assertEqual(result.raw, _FNS_QR_TEXT)
