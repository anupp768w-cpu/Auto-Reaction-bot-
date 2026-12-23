import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram import Bot
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import Update, Message

import access
import main
import premium
import premium_admin


class EditorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot("222:test")
        self.enterContext(patch.dict(os.environ, {
            "RAZORPAY_KEY_ID": "test", "RAZORPAY_KEY_SECRET": "test",
            "BINANCE_PAY_CERT_SN": "test", "BINANCE_PAY_SECRET": "test"
        }, clear=True))
        self.enterContext(patch.object(access, "premium_required", True))
        self.enterContext(patch.object(access, "_owner_cache", {}))
        self.saved = premium.defaults()
        self.enterContext(patch.object(access, "ADMINS", {12}))
        self.enterContext(patch.object(main, "ADMIN_IDS", {12}))
        self.enterContext(patch("premium.settings", side_effect=self.saved.copy))
        self.save = self.enterContext(patch("premium.save_settings", side_effect=self.saved.update))
        self.enterContext(patch("premium.current", return_value=None))
        self.enterContext(patch("db.is_banned", return_value=False))
        self.add_user = self.enterContext(patch("db.add_user", return_value=False))
        self.enterContext(patch("main._cached_is_banned", return_value=False))
        self.enterContext(patch("main._cached_setting", return_value="off"))
        self.calls = self.enterContext(patch.object(Bot, "__call__", new_callable=AsyncMock))
        self.enterContext(patch("upi_qr.render", return_value=b"png"))
        self.calls.return_value = Message(message_id=99, date=1, chat={"id":13,"type":"private"},
                                          text=access.GENERATING).as_(self.bot)
        await self.send("/admin")

    async def asyncTearDown(self):
        await self.bot.session.close()

    async def send(self, text, *, uid=12):
        user = {"id": uid, "is_bot": False, "first_name": "Tester"}
        msg = {"message_id": 2, "date": 1, "from": user, "chat": {"id": uid, "type": "private"}}
        if text.startswith(("adm:", "pay:")):
            event = {"callback_query": {"id": "cb", "from": user, "data": text,
                                        "message": msg, "chat_instance": "1"}}
        else:
            event = {"message": {**msg, "text": text}}
        self.calls.reset_mock()
        await main.dp.feed_update(self.bot, Update.model_validate({"update_id": 2, **event}))
        return self.calls.await_args.args[0]

    async def test_edit_preview_save_and_publish(self):
        admin = self.calls.await_args.args[0]
        self.assertIn("adm:premium", [b.callback_data for row in admin.reply_markup.inline_keyboard for b in row])
        self.assertIsInstance(await self.send("adm:premium"), EditMessageText)
        await self.send("adm:premium:inr")
        self.assertIn("positive", (await self.send("-1")).text)
        self.assertIn("99.00 INR", (await self.send("99")).text)
        await self.send("adm:premium:usdt")
        await self.send("2.50")
        await self.send("adm:premium:term")
        await self.send("1 month")
        await self.send("adm:premium:button")
        self.assertIn("single line", (await self.send("one\ntwo")).text)
        await self.send("Unlock")
        await self.send("adm:premium:notice")
        await self.send("My <notice>")
        await self.send("adm:premium:thanks")
        await self.send("Thank you!")
        preview = await self.send("adm:premium:preview")
        self.assertEqual(preview.reply_markup.inline_keyboard[0][0].text, "𝑈𝑛𝑙𝑜𝑐𝑘")
        self.assertEqual(preview.reply_markup.inline_keyboard[0][0].callback_data, "adm:premium:sample")
        self.assertIn("My &lt;notice&gt;", preview.text)
        self.assertIn("Thank you!", preview.text)
        self.assertIn("1 month", preview.text)
        self.save.assert_not_awaited()
        await self.send("adm:premium:back")
        await self.send("adm:premium:save")
        self.assertEqual(self.saved["term"], "1m")
        self.assertEqual(self.saved["inr"], "99.00")
        self.assertEqual(self.saved["usdt"], "2.50")
        msg = await self.send("/premium", uid=13)
        self.assertIsInstance(msg, SendMessage)
        self.assertIn("1 month", msg.text)
        self.assertIn("My &lt;notice&gt;", msg.text)
        self.assertEqual(msg.reply_markup.inline_keyboard[0][0].text, "𝑈𝑛𝑙𝑜𝑐𝑘")
        msg = await self.send("pay:methods", uid=13)
        self.assertEqual([row[0].callback_data for row in msg.reply_markup.inline_keyboard],
                         ["pay:Razorpay:99.00:1m", "pay:Binance Pay:2.50:1m"])

    async def test_toggle_uses_draft_and_rechecks_owners_after_save(self):
        with patch("db.set_setting") as save, patch("premium.current", return_value=None) as current:
            panel = await self.send("adm:premium")
            self.assertIn("Turn Premium OFF", panel.reply_markup.inline_keyboard[0][0].text)
            await self.send("adm:premium:require:off")
            await self.send("adm:premium:discard")
            save.assert_not_awaited()
            self.assertTrue(access.premium_required)
            await self.send("adm:premium:require:off")
            self.assertFalse(await access.owner_active({"owner_id": 13}))
            panel = await self.send("adm:premium:save")
            save.assert_awaited_once_with("premium_required", "off")
            self.assertIn("Premium OFF", panel.text)
            self.assertNotIn(13, access._owner_cache)
            self.assertTrue(await access.owner_active({"owner_id": 13}))
            self.assertTrue(await access.active(13))
            self.assertFalse(await access.owner_active(None))
            current.assert_awaited_once_with(13)
            self.assertIn("Free access", (await self.send("/premium", uid=13)).text)
            with patch("premium.create") as create:
                for data in ["pay:methods", "pay:Razorpay:49.00:lifetime", "pay:Binance Pay:1.00:lifetime"]:
                    self.assertIn("Free access", (await self.send(data, uid=13)).text)
                create.assert_not_awaited()
            self.assertTrue((await self.send("adm:premium:require:on", uid=13)).show_alert)
            await self.send("adm:premium:require:on")
            await self.send("adm:premium:save")
            save.assert_awaited_with("premium_required", "on")
            self.assertFalse(await access.owner_active({"owner_id": 13}))
            current.return_value = {"status": "paid", "expires_at": None}
            self.assertTrue(await access.active(15))
            self.save.assert_not_awaited()

    async def test_free_access_allows_main_menu_and_stops_notices(self):
        access.premium_required = False
        with patch("main._main_pending_channels", return_value=[]), patch("db.get_setting", return_value=""), \
             patch("main._QUALIFY_ON_START", False), patch("db.get_all_user_ids") as recipients:
            welcome = await self.send("/start", uid=13)
            self.assertIn(main.BTN_MY_BOTS, welcome.text)
            await access.notify_existing(self.bot)
            recipients.assert_not_awaited()

    async def test_free_mode_still_checks_pending_payments(self):
        access.premium_required = False
        previous = {"status": "pending"}
        with patch("premium.current", return_value=previous), patch("access.reconcile", return_value="pending") as check:
            await self.send("pay:check", uid=13)
            check.assert_awaited_once_with(previous, self.bot)

    async def test_restart_reads_flag_and_failed_write_keeps_requirement(self):
        sb = MagicMock()
        sb.table().select().limit().execute = AsyncMock()
        with patch("db.get_client", return_value=sb), patch("premium.check_schema"), \
             patch("db.get_setting", side_effect=["off", "on", "bad"]) as read, \
             patch.object(access, "issuer_name", None):
            for required in [False, True, True]:
                await access.initialize("TestManager")
                self.assertEqual(access.premium_required, required)
                read.assert_awaited_with("premium_required", "on")
        with patch("db.set_setting", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            await access.set_requirement(False)
        self.assertTrue(access.premium_required)

    async def test_restore_button_label(self):
        self.saved["button"] = "Go"
        await self.send("adm:premium")
        await self.send("adm:premium:button")
        await self.send("adm:premium:reset:button")
        await self.send("adm:premium:save")
        self.assertEqual(access.button_text(self.saved), "𝐺𝑒𝑡 𝐴𝑐𝑐𝑒𝑠𝑠")

    async def test_supporter_directory_is_private_and_alert_toggle_is_per_admin(self):
        admin = self.calls.await_args.args[0]
        self.assertIn("adm:supporters", [b.callback_data for row in admin.reply_markup.inline_keyboard for b in row])
        with patch("supporters.page", return_value=("Directory", None)) as page, patch("db.set_setting") as save:
            with patch("access.active", return_value=True):
                denied = await self.send("adm:supporters:all:0:off", uid=13)
            self.assertTrue(denied.show_alert)
            save.assert_not_awaited()
            page.assert_not_awaited()
            msg = await self.send("adm:supporters")
            self.assertTrue(msg.protect_content)
            page.assert_awaited_once_with(12, "all", 0)
            await self.send("adm:supporters:active:0:off")
            save.assert_awaited_once_with("premium_payment_alerts_12", "off")
            page.assert_awaited_with(12, "active", 0)

    async def test_discard_and_toggle(self):
        await self.send("adm:premium")
        await self.send("adm:premium:term")
        await self.send("adm:premium:choose:6m")
        await self.send("adm:premium:discard")
        self.save.assert_not_awaited()
        await self.send("adm:premium:toggle:inr")
        await self.send("adm:premium:save")
        self.assertEqual(self.saved["term"], "lifetime")
        self.assertEqual(list(premium.plans(self.saved)), ["Binance Pay"])

    async def test_paid_user_cannot_edit(self):
        with patch("access.active", return_value=True):
            denied = await self.send("adm:premium:save", uid=13)
            self.assertTrue(denied.show_alert)
            self.save.assert_not_awaited()

    async def test_stale_duration_and_pending_order(self):
        self.saved["term"] = "1m"
        with patch("premium.create") as create:
            for old in ["pay:Razorpay:49.00", "pay:Razorpay:49.00:lifetime", "pay:Razorpay:10.00:1m"]:
                self.assertTrue((await self.send(old, uid=13)).show_alert)
            previous = dict(status="pending", amount=49, provider="Razorpay", access_term="3m")
            with patch("premium.current", return_value=previous):
                msg = await self.send("pay:Razorpay:49.00:1m", uid=13)
                self.assertIn("original price", msg.text)
            create.assert_not_awaited()

    async def test_monthly_checkout_uses_saved_plan(self):
        self.saved.update(term="1m", inr="79.50")
        order = dict(status="pending", amount=79.5, provider="Razorpay", access_term="1m",
                     currency="INR", url="https://example.com/qr")
        with patch("premium.create", return_value=order) as create:
            msg = await self.send("pay:Razorpay:79.50:1m", uid=13)
            self.add_user.assert_awaited_once_with(13, username=None, first_name="Tester")
            create.assert_awaited_once_with(13, 222, "Razorpay", "79.50", "INR", "1m")
            self.assertIn("1 month", msg.media.caption)


class TermTests(unittest.IsolatedAsyncioTestCase):
    def test_calendar_and_input(self):
        start = datetime(2024, 1, 31, 4, 10, tzinfo=timezone.utc)
        self.assertEqual(premium.expiry(start, "1m"), start.replace(month=2, day=29))
        self.assertEqual(premium.expiry(start.replace(month=2, day=29), "1y"),
                         start.replace(year=2025, month=2, day=28))
        self.assertEqual(premium.expiry(start, "2w"), start + timedelta(days=14))
        self.assertIsNone(premium.expiry(start, "lifetime"))
        for text, term in [("1 months", "1m"), ("Lifetime", "lifetime"), ("8 hours", "8h"),
                           ("3 years", "3y"), ("2 weeks", "2w"), ("25d", "25d")]:
            self.assertEqual(premium.parse_term(text), term)
        for text in ("-1", "0d", "1 minute", "1.2m", "100000y", "x"):
            with self.assertRaises(ValueError):
                premium.parse_term(text)
        for text in ("1.001", "-1", "1e3", "0", "NaN"):
            with self.assertRaises(ValueError):
                premium_admin.validate("usdt", text)

    async def test_button_uses_ui_settings_without_changing_the_plan_schema(self):
        sb = MagicMock()
        table = sb.table.return_value
        table.upsert.return_value.execute = AsyncMock()
        table.select.return_value.execute = AsyncMock(return_value=SimpleNamespace(data=[{"key": "term", "value": "1m"}]))
        with patch("db.get_client", return_value=sb), patch("db.set_setting") as save, \
             patch("db.get_setting", return_value="Unlock"):
            await premium.save_settings({"term": "1m", "button": "Unlock"})
            save.assert_awaited_once_with("premium_button_text", "Unlock")
            table.upsert.assert_called_once_with([{"key": "term", "value": "1m"}], on_conflict="key")
            config = await premium.settings()
            self.assertEqual(config["button"], "Unlock")
            self.assertEqual(config["term"], "1m")

    async def test_verified_order_retains_its_own_term(self):
        sb = MagicMock()
        update = sb.table.return_value.update
        update.return_value.eq().eq().execute = AsyncMock(return_value=SimpleNamespace(data=[{}]))
        with patch("db.get_client", return_value=sb), patch("premium.verify", return_value="paid"):
            order = {"reference": "test", "access_term": "15d"}
            self.assertEqual(await premium.settle(order), "paid")
            start = datetime.fromisoformat(order["paid_at"])
            self.assertEqual(datetime.fromisoformat(order["expires_at"]), start + timedelta(days=15))
            self.assertIn("UTC", access.active_text(order))
            self.assertEqual(update.call_args.args[0]["expires_at"], order["expires_at"])

    async def test_expiry_allows_renewal_and_preserves_lifetime(self):
        sb = MagicMock()
        table = sb.table.return_value
        order = dict(reference="receipt", status="paid", expires_at=None)
        result = SimpleNamespace(data=[order])
        table.select().eq().in_().limit().execute = AsyncMock(return_value=result)
        close = table.update.return_value.eq().eq().lte.return_value
        close.execute = AsyncMock()
        with patch("db.get_client", return_value=sb), patch.object(access, "ADMINS", set()):
            self.assertTrue(await access.active(77))
            close.execute.assert_not_awaited()
            order["expires_at"] = "2020-01-01T00:00:00Z"
            self.assertFalse(await access.active(77))
            table.update.assert_called_once_with({"status": "closed"})
            close.execute.assert_awaited_once()

    async def test_owner_cache_cannot_extend_paid_access(self):
        uid = 12345
        access._owner_cache.clear()
        end = datetime.now(timezone.utc) + timedelta(seconds=3)
        with patch("premium.current", return_value=dict(status="paid", expires_at=end.isoformat())):
            self.assertTrue(await access.owner_active({"owner_id": uid}))
            self.assertLessEqual(access._owner_cache[uid][0] - access.time.monotonic(), 3)

    async def test_legacy_installation_survives_before_migration(self):
        sb = MagicMock()
        failure = premium.APIError({"code": "42703", "message": "column premium_orders.access_term does not exist"})
        sb.table().select().limit().execute = AsyncMock(side_effect=failure)
        with patch.object(premium, "legacy_schema", False), self.assertLogs("premium", level="WARNING"):
            await premium.check_schema(sb)
            self.assertTrue(premium.legacy_schema)
            self.assertEqual((await premium.settings())["term"], "lifetime")
            with self.assertRaises(ValueError):
                await premium.create(77, 123, "Razorpay", "49", "INR", "1m")
            insert = sb.table.return_value.insert
            insert.return_value.execute = AsyncMock()
            with patch("db.get_client", return_value=sb), patch("premium.checkout", return_value=("qr", "https://example.com/qr")):
                await premium.create(77, 123, "Razorpay", "49", "INR")
            self.assertNotIn("access_term", insert.call_args.args[0])
