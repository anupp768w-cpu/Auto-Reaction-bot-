import unittest
from unittest.mock import AsyncMock, patch

import httpx
from postgrest import AsyncPostgrestClient

import access
import premium
import supporters


def purchase(uid, **fields):
    row = dict(user_id=uid, amount=49, currency="INR", provider="Razorpay",
               status="paid", access_term="lifetime", expires_at=None,
               paid_at="2025-01-01T00:00:00Z", created_at="2025-01-01T00:00:00Z")
    return {**row, **fields}


class PaymentAlerts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = AsyncMock()
        self.enterContext(patch.object(access, "ADMINS", {11, 12, -123}))
        self.enterContext(patch("premium.settings", return_value=premium.defaults()))
        self.profile = self.enterContext(patch("db.get_user", return_value={
            "first_name": "Sam <A> & Co", "username": "example_user"}))
        self.pref = self.enterContext(patch("db.get_setting", return_value="on"))

    async def test_once_per_verified_order_with_opt_out(self):
        self.pref.side_effect = lambda key, default: "off" if key.endswith("_12") else default
        order = purchase(42, access_term="1m", expires_at="2099-02-01T12:00:00+00:00")
        with patch("premium.settle", side_effect=["pending", "closed", "paid", "unchanged"]):
            for _ in range(4):
                await access.reconcile(order, self.bot)
        calls = {call.args[0]: call for call in self.bot.send_message.await_args_list}
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(set(calls), {42, 11})
        msg = calls[11].args[1]
        for expected in ("Sam &lt;A&gt; &amp; Co", "@example_user", "<code>42</code>",
                         "49.00 INR", "Razorpay", "1 month", "01 Feb 2099"):
            self.assertIn(expected, msg)
        self.assertTrue(calls[11].kwargs["protect_content"])
        self.assertEqual(calls[11].kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "adm:supporters")
        self.profile.assert_awaited_once_with(42)

    async def test_blocked_buyer_and_admin_do_not_prevent_other_alerts(self):
        delivered = []

        async def send(uid, *args, **kwargs):
            if uid in (42, 11):
                raise RuntimeError("unreachable")
            delivered.append(uid)

        self.bot.send_message.side_effect = send
        with patch("premium.settle", return_value="paid"), self.assertLogs(level="WARNING"):
            result = await access.reconcile(purchase(42), self.bot)
        self.assertEqual(result, "paid")
        self.assertEqual(delivered, [12])

    async def test_missing_profile_uses_id(self):
        self.profile.side_effect = RuntimeError("profiles unavailable")
        order = purchase(42, provider="Binance Pay", currency="USDT", amount=1.25)
        with self.assertLogs("supporters", level="WARNING"):
            await supporters.notify(self.bot, order, {11})
        text = self.bot.send_message.await_args.args[1]
        self.assertIn("<code>42</code>", text)
        self.assertIn("1.25 USDT", text)
        self.assertIn("Lifetime", text)


class Directory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.orders = []
        self.profiles = []
        self.requests = []

        def respond(request):
            self.requests.append(request.url)
            if request.url.path.endswith("premium_orders"):
                return httpx.Response(200, json=self.orders)
            return httpx.Response(200, json=self.profiles)

        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        sb = AsyncPostgrestClient("https://example.invalid/rest/v1", http_client=client)
        self.enterContext(patch("db.get_client", return_value=sb))
        self.enterContext(patch("db.get_setting", return_value="on"))

    async def test_renewal_expiry_and_paid_history(self):
        past = "2020-01-03T12:00:00Z"
        self.orders = [purchase(1), purchase(2, access_term="1m", expires_at=past),
                       purchase(1, status="closed", expires_at=past, access_term="1w"),
                       purchase(3, paid_at=None)]
        self.profiles = [{"user_id": 1, "first_name": "Buyer <1>", "username": "owner"},
                         {"user_id": 2, "first_name": "Former Buyer", "username": None}]
        text, _ = await supporters.page(11, "all", 0)
        self.assertIn("<b>3</b> supporters · <b>2</b> active · <b>4</b> payments", text)
        self.assertEqual(text.count("Buyer &lt;1&gt;"), 1)
        self.assertIn("2 payments", text)
        self.assertIn("Expired 03 Jan 2020", text)
        self.assertIn("<code>3</code>", text)
        query = self.requests[0].params
        self.assertEqual(query["or"], "(status.eq.paid,and(status.eq.closed,paid_at.not.is.null))")
        self.assertNotIn("url", query["select"])
        active, _ = await supporters.page(11, "active", 0)
        self.assertNotIn("Former Buyer", active)
        self.assertIn("@owner", active)

    async def test_pagination_fetches_only_visible_names(self):
        self.orders = [purchase(i) for i in range(1, 10)]
        text, keys = await supporters.page(11, "all", 0)
        self.assertIn("Page 1/2", text)
        self.assertEqual(keys.inline_keyboard[0][0].callback_data, "adm:supporters:all:1")
        self.assertEqual(self.requests[-1].params["user_id"], "in.(1,2,3,4,5,6,7,8)")
        text, keys = await supporters.page(11, "all", 1)
        self.assertIn("Page 2/2", text)
        self.assertEqual(self.requests[-1].params["user_id"], "in.(9)")
        self.assertEqual(keys.inline_keyboard[0][0].callback_data, "adm:supporters:all:0")

    async def test_legacy_empty_directory(self):
        with patch.object(premium, "legacy_schema", True):
            text, _ = await supporters.page(11, "all", 0)
        self.assertIn("No verified payments yet", text)
        self.assertEqual(self.requests[0].params["status"], "eq.paid")
        self.assertNotIn("paid_at", self.requests[0].params["select"])
