"""Render only the verified UPI QR from the merchant's order image."""
import asyncio
from decimal import Decimal
from io import BytesIO
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp
from PIL import Image
import zxingcpp

MAX_BYTES = 4 * 1024 * 1024
IMAGE_DOMAINS = ("rzp.io", "razorpay.com", "razorpay.in", "razorpaycdn.com")


async def download(url):
    # Never attach merchant credentials to the public QR image request.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
        for _ in range(4):
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.username or parsed.port not in (443, None)
                    or not any(host == d or host.endswith("." + d) for d in IMAGE_DOMAINS)):
                raise ValueError("Unexpected QR image host")
            async with client.get(url, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    content.extend(chunk)
                    if len(content) > MAX_BYTES:
                        raise ValueError("QR image too large")
                return bytes(content)
    raise ValueError("Too many image redirects")


def plain_png(image_bytes, amount):
    with Image.open(BytesIO(image_bytes), formats=("PNG", "JPEG", "WEBP")) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("QR image dimensions too large")
        codes = zxingcpp.read_barcodes(image.convert("L"), formats=zxingcpp.BarcodeFormat.QRCode)
    payloads = {code.bytes for code in codes if code.bytes.lower().startswith(b"upi://pay?")}
    if len(payloads) != 1:
        raise ValueError("Expected one UPI payment code")
    payload = payloads.pop()
    uri = payload.decode("utf-8")
    params = parse_qs(urlsplit(uri).query, keep_blank_values=True)
    amounts = params.get("am", [])
    if (len(amounts) != 1 or Decimal(amounts[0]) != Decimal(str(amount))
            or params.get("cu", ["INR"]) != ["INR"] or not params.get("pa", [""])[0]):
        raise ValueError("UPI details do not match this order")

    # Preserve the original bytes, including any merchant signature and reference.
    qr = zxingcpp.create_barcode(uri, zxingcpp.BarcodeFormat.QRCode)
    output = Image.fromarray(qr.to_image(scale=12, add_quiet_zones=True))
    scanned = zxingcpp.read_barcode(output, formats=zxingcpp.BarcodeFormat.QRCode)
    if not scanned or scanned.bytes != payload:
        raise ValueError("QR round-trip verification failed")
    buf = BytesIO()
    output.save(buf, format="PNG")
    return buf.getvalue()


async def render(order):
    image = await download(order["url"])
    return await asyncio.to_thread(plain_png, image, order["amount"])
