import asyncio
import unittest
import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram import Bot
from aiogram.types import Update
from aiogram.methods import EditMessageMedia, EditMessageText, SendMessage

import access
import premium
import main
import worker_manager


class PremiumTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(access, "issuer_name", "CentralBot"))
        self.enterContext(patch.object(access, "ADMINS", set()))
        self.config = premium.defaults()
        self.enterContext(patch("premium.settings", return_value=self.config))
        self.enterContext(patch("premium.current", return_value=None))
        self.enterContext(patch("premium.plans", return_value={
            "Razorpay": ("49.00", "INR"), "Binance Pay": ("1.00", "USDT")}))
        self.order = dict(reference="ref", provider="Razorpay", url="https://example.com/qr",
                          user_id=77, amount=49, currency="INR", status="pending", bot_id=123)
        self.bot = Bot("123:test")
        self.worker = Bot("456:test")
        self.dp = worker_manager._build_dispatcher()
        self.calls = self.enterContext(patch.object(Bot, "__call__", new_callable=AsyncMock))
        self.calls.return_value = self.update(access.GENERATING).message.as_(self.bot)
        self.render = self.enterContext(patch("upi_qr.render", return_value=b"png"))
        self.active = self.enterContext(patch("access.active", return_value=False))
        self.enterContext(patch("db.is_banned", return_value=False))
        self.enterContext(patch("main._cached_is_banned", return_value=False))
        self.enterContext(patch("main._cached_setting", return_value="off"))
        self.enterContext(patch("db.add_user", return_value=False))
        access._owner_cache.clear()

    async def asyncTearDown(self):
        await self.bot.session.close()
        await self.worker.session.close()

    def update(self, text="/start", **fields):
        return Update.model_validate({"update_id": 1, "message": {
            "message_id": 1, "date": 1, "text": text,
            "from": {"id": 77, "is_bot": False, "first_name": "User"},
            "chat": {"id": 77, "type": "private"}, **fields}})

    def callback(self, data, chat_id=77):
        msg = self.update().message.model_dump(by_alias=True)
        msg["chat"]["id"] = chat_id
        return Update.model_validate({"update_id": 2, "callback_query": {
            "id": "cb", "from": msg["from"], "message": msg, "chat_instance": "1", "data": data}})

    async def test_main_and_worker(self):
        for text in ["/start", "/premium", "/about", "📋 My Bots"]:
            self.calls.reset_mock()
            await main.dp.feed_update(self.bot, self.update(text))
            self.calls.assert_awaited_once()
            msg = self.calls.await_args.args[0]
            self.assertIsInstance(msg, SendMessage)
            self.assertEqual(msg.text, access.notice(self.config))
            self.assertIn("<i>", msg.text)
            self.assertIn("/premium", msg.text)
            self.assertIn("/paysupport", msg.text)
            self.assertIn("49.00 INR or 1.00 USDT", msg.text)
            [[button]] = msg.reply_markup.inline_keyboard
            self.assertEqual(button.text, "𝐺𝑒𝑡 𝐴𝑐𝑐𝑒𝑠𝑠")
            self.assertEqual(button.callback_data, "pay:methods")
        for text in ["/start", "/premium"]:
            await self.dp.feed_update(self.worker, self.update(text))
            link = self.calls.await_args.args[0]
            self.assertIsInstance(link, SendMessage)
            self.assertEqual(link.text, access.notice(self.config))
            self.assertEqual(link.reply_markup.inline_keyboard[0][0].text, "𝐺𝑒𝑡 𝐴𝑐𝑐𝑒𝑠𝑠")
            self.assertEqual(link.reply_markup.inline_keyboard[0][0].url, "https://t.me/CentralBot?start=premium")

    async def test_qr_checkout(self):
        with patch("premium.current", return_value=None), patch("premium.create", return_value=self.order) as create:
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:49.00"))
        create.assert_awaited_once_with(77, 123, "Razorpay", "49.00", "INR", "lifetime")
        output = self.calls.await_args.args[0]
        self.assertEqual(self.calls.await_args_list[-2].args[0].text, "<i>Generating QR…</i>")
        self.assertIsInstance(output, EditMessageMedia)
        self.assertEqual(output.media.media.data, b"png")
        self.assertIn("49 INR", output.media.caption)
        self.assertIn("<i>", output.media.caption)
        self.render.assert_awaited_once_with(self.order)
        self.assertEqual(output.reply_markup.inline_keyboard[-1][0].callback_data, "pay:check")

    async def test_direct_upi_and_method_picker(self):
        with patch("premium.plans", return_value={"Razorpay": ("49.00", "INR")}):
            await main.dp.feed_update(self.bot, self.update("/premium"))
            [[button]] = self.calls.await_args.args[0].reply_markup.inline_keyboard
            self.assertEqual(button.text, "𝐺𝑒𝑡 𝐴𝑐𝑐𝑒𝑠𝑠")
            self.assertEqual(button.callback_data, "pay:Razorpay:49.00:lifetime")
        with patch("premium.create") as create:
            await main.dp.feed_update(self.bot, self.callback("pay:methods"))
            rows = self.calls.await_args.args[0].reply_markup.inline_keyboard
            self.assertEqual([unicodedata.normalize("NFKC", row[0].text) for row in rows],
                             ["UPI QR · 49.00 INR", "Binance Pay · 1.00 USDT"])
            create.assert_not_awaited()

    async def test_failed_qr_replaces_progress_and_retry_reuses_order(self):
        self.render.side_effect = ValueError("bad image")
        with patch("premium.current", return_value=self.order), patch("premium.create") as create, \
             self.assertLogs("access", level="WARNING"):
            await main.dp.feed_update(self.bot, self.update("/premium"))
            output = self.calls.await_args.args[0]
            self.assertIsInstance(output, EditMessageText)
            self.assertIn("/premium", output.text)
            self.assertIn("/paysupport", output.text)
            create.assert_not_awaited()

    async def test_failed_order_creation_clears_progress(self):
        with patch("premium.create", side_effect=TimeoutError), self.assertLogs("access", level="WARNING"):
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:49.00:lifetime"))
            self.assertEqual(self.calls.await_args_list[-2].args[0].text, access.GENERATING)
            self.assertIsInstance(self.calls.await_args.args[0], EditMessageText)
            self.render.assert_not_awaited()

    async def test_binance_checkout(self):
        order = dict(self.order, provider="Binance Pay", currency="USDT", amount=1, url="https://pay.binance.com/test")
        with patch("premium.current", return_value=None), patch("premium.create", return_value=order) as create:
            await main.dp.feed_update(self.bot, self.callback("pay:Binance Pay:1.00"))
        create.assert_awaited_once_with(77, 123, "Binance Pay", "1.00", "USDT", "lifetime")
        msg = self.calls.await_args.args[0]
        self.assertEqual(msg.reply_markup.inline_keyboard[0][0].url, order["url"])
        self.assertEqual(msg.reply_markup.inline_keyboard[0][0].text, "𝐺𝑒𝑡 𝐴𝑐𝑐𝑒𝑠𝑠")
        self.render.assert_not_awaited()

    async def test_no_new_checkout_for_pending_paid_or_invalid_request(self):
        with patch("premium.current", return_value=self.order) as current, patch("premium.create") as create:
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:1"))
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:49.00", 90))
            await self.dp.feed_update(self.worker, self.callback("pay:Razorpay:49.00"))
            current.assert_not_awaited()
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:49.00"))
            self.assertIsInstance(self.calls.await_args.args[0], EditMessageMedia)
            await main.dp.feed_update(self.bot, self.callback("pay:Binance Pay:1.00"))
            self.assertIn("pending", self.calls.await_args.args[0].text)
            current.return_value = dict(self.order, status="paid")
            await main.dp.feed_update(self.bot, self.callback("pay:Razorpay:49.00"))
            self.assertEqual(self.calls.await_args.args[0].text, access.active_text(current.return_value))
            create.assert_not_awaited()

    async def test_payment_check_is_bound_to_sender(self):
        with patch("premium.current", return_value=self.order) as current, patch("premium.settle", return_value="pending"):
            await main.dp.feed_update(self.bot, self.callback("pay:check"))
            current.assert_awaited_once_with(77)
            self.assertIn("pending", self.calls.await_args.args[0].text)

    async def test_duplicate_verification_sends_one_receipt(self):
        sb = MagicMock()
        query = sb.table.return_value.update.return_value.eq.return_value.eq.return_value
        query.execute = AsyncMock(side_effect=[SimpleNamespace(data=[{}]), SimpleNamespace(data=[])])
        bot = AsyncMock()
        access._owner_cache[77] = (9999999, False)
        with patch("db.get_client", return_value=sb), patch("premium.verify", return_value="paid"):
            for _ in range(2):
                await access.reconcile(self.order, bot)
        self.assertNotIn(77, access._owner_cache)
        bot.send_message.assert_awaited_once_with(77, access.receipt(self.config, self.order))

    async def test_resume_pending_orders(self):
        bot = AsyncMock()
        bot.id = 123
        with patch("premium.pending_orders", return_value=[self.order]) as pending, \
             patch("premium.settle", return_value="paid") as settle, \
             patch("access.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await access.monitor(bot)
        pending.assert_awaited_once_with([123])
        settle.assert_awaited_once_with(self.order)
        bot.send_message.assert_awaited_once_with(77, access.receipt(self.config, self.order))

    async def test_disabled_providers_do_not_send_notices_or_grant_access(self):
        bot = AsyncMock()
        with patch("premium.plans", return_value={}), self.assertLogs("access", level="WARNING"):
            await access.notify_existing(bot)
            bot.send_message.assert_not_awaited()
            await main.dp.feed_update(self.bot, self.update())
            msg = self.calls.await_args.args[0]
            self.assertIsNone(msg.reply_markup)
            self.assertIn("unavailable", msg.text)

    async def test_unpaid_callbacks_cannot_bypass_gate(self):
        for dp, bot, data in [(main.dp, self.bot, "mainfj:check"), (self.dp, self.worker, "check_join")]:
            await dp.feed_update(bot, self.callback(data))
            self.assertEqual(self.calls.await_args.args[0].text, access.notice(self.config))

    async def test_paid_main_and_worker(self):
        self.active.return_value = True
        with patch("main._main_pending_channels", return_value=[]), patch("main._send_main_welcome") as welcome, \
             patch("main._QUALIFY_ON_START", False):
            await main.dp.feed_update(self.bot, self.update())
            welcome.assert_awaited_once()
        with patch("worker_manager._get_row_safe", return_value=None), patch("worker_manager._react_to_post"), \
             patch("worker_manager._pending_channels", return_value=[]), patch("worker_manager._username_of"), \
             patch("worker_manager._send_welcome") as welcome:
            await self.dp.feed_update(self.worker, self.update())
            welcome.assert_awaited_once()

    async def test_reactions(self):
        post = self.update().message.model_dump()
        post["chat"] = {"type":"channel", "id":-123}
        update = Update.model_validate({"update_id":2,"channel_post":post})
        with patch("worker_manager._get_row_safe",return_value={"owner_id":88}), \
             patch("worker_manager._chat_reaction_config",return_value=(True,["👍"],False)), \
             patch("worker_manager._react_to_post") as react:
            await self.dp.feed_update(self.worker,update)
            react.assert_not_awaited()
            self.active.assert_awaited_with(88, owner=True)
            self.active.return_value = True
            access._owner_cache.clear()
            await self.dp.feed_update(self.worker,update)
            react.assert_awaited_once()

    async def test_free_mode_worker_reacts_without_owner_payment(self):
        post = {"message_id": 1, "date": 1, "chat": {"id": -123, "type": "channel"}}
        with patch.object(access, "premium_required", False), \
             patch("worker_manager._get_row_safe", return_value={"owner_id": 88}), \
             patch("worker_manager._chat_reaction_config", return_value=(True, ["🔥"], False)), \
             patch("worker_manager._react_to_post") as react:
            for event in ("channel_post", "edited_channel_post"):
                await self.dp.feed_update(self.worker, Update.model_validate({"update_id": 1, event: post}))
            self.assertEqual(react.await_count, 2)
            self.active.assert_not_awaited()

    async def test_notices(self):
        sb = MagicMock()
        table = sb.table.return_value
        table.select().eq().execute = AsyncMock(side_effect=[SimpleNamespace(data=[]),SimpleNamespace(data=[{}])])
        table.upsert.return_value.execute = AsyncMock()
        bot = AsyncMock()
        with patch("db.get_client", return_value=sb), patch("db.get_all_user_ids",return_value=[77,78]):
            await access.notify_existing(bot)
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.args[0],77)
