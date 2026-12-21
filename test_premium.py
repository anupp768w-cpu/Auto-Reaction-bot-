import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import premium


class Verification(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "RAZORPAY_KEY_ID": "test", "RAZORPAY_KEY_SECRET": "test",
            "BINANCE_PAY_CERT_SN": "test", "BINANCE_PAY_SECRET": "test",
        }, clear=True))
        self.order = dict(provider="Razorpay", reference="ref", provider_id="qr_test",
                          amount="49.00", currency="INR")
        self.qr = dict(id="qr_test", type="upi_qr", notes={"reference": "ref"},
                       usage="single_use", fixed_amount=True, payment_amount=4900,
                       payments_count_received=1, payments_amount_received=4900,
                       status="closed", close_reason="paid")
        self.payment = dict(currency="INR", amount=4900, amount_refunded=0, status="captured")
        self.binance_order = dict(provider="Binance Pay", reference="ref", provider_id="123",
                                  amount=1, currency="USDT")

    def test_settings(self):
        self.assertEqual(premium.plans(), {"Razorpay": ("49.00", "INR"), "Binance Pay": ("1.00", "USDT")})
        with patch.dict(os.environ, clear=True):
            self.assertEqual(premium.plans(), {})
        with patch.dict(os.environ, {"PREMIUM_INR": "0.001", "PREMIUM_USDT": "-1"}):
            with self.assertLogs("premium", level="ERROR"):
                self.assertEqual(premium.plans(), {})

    async def test_create_qr(self):
        url = "https://example.com/qr"
        with patch("premium.request", return_value=dict(id="qr_test", image_url=url)) as request:
            self.assertEqual(await premium.checkout(self.order), ("qr_test", url))
        self.assertEqual(request.await_args.args, ("POST", "https://api.razorpay.com/v1/payments/qr_codes"))
        data = request.await_args.kwargs["json"]
        self.assertEqual(data["type"], "upi_qr")
        self.assertEqual(data["usage"], "single_use")
        self.assertTrue(data["fixed_amount"])
        self.assertEqual(data["payment_amount"], 4900)
        self.assertEqual(data["notes"]["reference"], "ref")

    async def test_verify_captured_payment(self):
        with patch("premium.request", side_effect=[self.qr, {"items": [self.payment]}]) as request:
            self.assertEqual(await premium.verify(self.order), "paid")
        self.assertEqual(request.await_args.args, ("GET", premium.RAZOR + "/qr_test/payments"))

    async def test_reject_qr_mismatch(self):
        for key, value in [("notes", {"reference": "other"}), ("id", "another"), ("payment_amount", 1),
                           ("payments_amount_received", 49), ("usage", "multiple_use")]:
            with self.subTest(key=key), patch("premium.request", return_value={**self.qr, key: value}):
                with self.assertRaises(ValueError):
                    await premium.verify(self.order)

    async def test_uncaptured_or_incorrect_payment(self):
        for key, value in [("amount", 49), ("status", "authorized"), ("currency", "USD"),
                           ("amount_refunded", 4900), ("refund_status", "partial")]:
            responses = [self.qr, {"items": [{**self.payment, key: value}]}]
            with self.subTest(key=key), patch("premium.request", side_effect=responses):
                self.assertEqual(await premium.verify(self.order), "pending")

    async def test_empty_qr(self):
        qr = dict(self.qr, payments_count_received=0, payments_amount_received=0, close_reason="expired")
        with patch("premium.request", return_value=qr):
            self.assertEqual(await premium.verify(self.order), "closed")
            qr["status"] = "active"
            self.assertEqual(await premium.verify(self.order), "pending")

    async def test_binance_request_signature(self):
        data = dict(prepayId="123", checkoutUrl="https://pay.binance.com/checkout/test")
        with patch("premium.request", return_value=dict(status="SUCCESS", code="000000", data=data)) as request:
            self.assertEqual(await premium.checkout(self.binance_order), ("123", data["checkoutUrl"]))
        self.assertEqual(request.await_args.args, ("POST", premium.BINANCE + "/v3/order"))
        headers = request.await_args.kwargs["headers"]
        body = request.await_args.kwargs["data"]
        self.assertEqual(json.loads(body)["merchantTradeNo"], "ref")
        self.assertEqual(json.loads(body)["currency"], "USDT")
        signed = b"\n".join([headers["BinancePay-Timestamp"].encode(), headers["BinancePay-Nonce"].encode(), body, b""])
        expected = hmac.new(b"test", signed, hashlib.sha512).hexdigest().upper()
        self.assertEqual(headers["BinancePay-Signature"], expected)

    async def test_binance(self):
        result = dict(prepayId=123, merchantTradeNo="ref", currency="USDT", orderAmount="1.00", status="PAID")
        with patch("premium.binance", return_value=result) as request:
            self.assertEqual(await premium.verify(self.binance_order), "paid")
            request.assert_awaited_once_with("/v2/order/query", {"merchantTradeNo": "ref"})
            for key, value in [("orderAmount", "0.1"), ("currency", "BTC"), ("prepayId", 124),
                               ("merchantTradeNo", "another")]:
                with patch.dict(result, {key: value}), self.assertRaises(ValueError):
                    await premium.verify(self.binance_order)
            result["status"] = "PENDING"
            self.assertEqual(await premium.verify(self.binance_order), "pending")
            result["status"] = "EXPIRED"
            self.assertEqual(await premium.verify(self.binance_order), "closed")

    async def test_create_order_saves_user_and_qr(self):
        sb = MagicMock()
        insert = sb.table.return_value.insert
        insert.return_value.execute = AsyncMock()
        with patch("db.get_client", return_value=sb), patch("premium.checkout", return_value=("qr_1", "https://example.com/qr")):
            order = await premium.create(77, 123, "Razorpay", "49.00", "INR")
        insert.assert_called_once_with(order)
        self.assertEqual((order["user_id"], order["bot_id"], order["status"]), (77, 123, "pending"))
        self.assertEqual(order["provider_id"], "qr_1")
