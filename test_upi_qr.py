import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image
import zxingcpp

import upi_qr


class PlainQRTests(unittest.IsolatedAsyncioTestCase):
    payload = b"upi://pay?pa=demo%40example.invalid&pn=TEST%20ONLY&am=49.00&cu=INR&tr=TEST&sign=A%2B1%3D"

    def fixture(self, payload):
        barcode = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
        qr = Image.fromarray(barcode.to_image(scale=8))
        poster = Image.new("RGB", (qr.width + 180, qr.height + 250), "navy")
        poster.paste(qr, (90, 130))
        stream = BytesIO()
        poster.save(stream, format="JPEG", quality=92)
        return stream.getvalue()

    async def test_plain_png_preserves_exact_payment_payload(self):
        with patch("upi_qr.download", return_value=self.fixture(self.payload)):
            png = await upi_qr.render({"url": "https://rzp.io/i/test", "amount": "49"})
        image = Image.open(BytesIO(png))
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.width, image.height)
        self.assertEqual(set(image.tobytes()), {0, 255})
        self.assertEqual(image.getpixel((0, 0)), 255)
        scanned = zxingcpp.read_barcode(image)
        self.assertEqual(scanned.content_type, zxingcpp.ContentType.Text)
        self.assertEqual(scanned.bytes, self.payload)
        # Telegram may transcode photos. Test a second scan after JPEG conversion.
        uploaded = BytesIO()
        image.save(uploaded, "JPEG", quality=80)
        self.assertEqual(zxingcpp.read_barcode(Image.open(uploaded)).bytes, self.payload)

    def test_reject_wrong_payment(self):
        for payload in [self.payload.replace(b"49.00", b"9.00"), self.payload.replace(b"INR", b"USD"),
                        b"https://example.com", self.payload + b"&am=100"]:
            with self.assertRaises(ValueError):
                upi_qr.plain_png(self.fixture(payload), 49)

    async def test_reject_untrusted_image_urls(self):
        for url in ("http://rzp.io/i/test", "https://rzp.io.example.com/test", "https://example.com/"):
            with self.assertRaises(ValueError):
                await upi_qr.download(url)
