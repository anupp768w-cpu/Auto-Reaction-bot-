"""Offline tests of Telegram inventory, access rules and clipboard output."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram import Bot
from aiogram.methods import SendDocument
from aiogram.types import Message, Update

import access
import main
import premium
import worker_manager as workers


class InventoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = {}
        self.rows = []
        self.enterContext(patch.object(workers, "running_workers", self.registry))
        self.enterContext(patch.object(workers, "_BASE_URL", "https://example.invalid"))
        self.enterContext(patch.object(access, "ADMINS", {7}))
        self.enterContext(patch.object(access, "premium_required", True))
        self.enterContext(patch("db.get_all_active_bots", return_value=self.rows))
        self.paid = self.enterContext(patch("premium.paid_user_ids", return_value={8}))

    def worker(self, number, name, owner=8, polling=False):
        token = f"{number}:test"
        self.rows.append({"token": token, "owner_id": owner, "bot_username": "old_name"})
        bot = SimpleNamespace(id=number, get_me=AsyncMock(return_value=SimpleNamespace(
            id=number, username=name, is_bot=True)), get_webhook_info=AsyncMock(
                return_value=SimpleNamespace(url="" if polling else workers._webhook_url(token))))
        self.registry[token] = dict(mode="polling" if polling else "webhook", bot=bot, webhook_ok=True,
                                    task=SimpleNamespace(done=lambda: False), polling_ok=True)
        return bot

    async def test_online_eligible_valid_distinct_names_only(self):
        stopped = self.worker(1, "StoppedBot")
        self.registry["1:test"]["webhook_ok"] = False
        nonpayer = self.worker(2, "FreeBot", owner=20)
        self.worker(3, "WrongRouteBot").get_webhook_info.return_value.url = "https://different.invalid"
        self.worker(4, "TimeoutBot").get_me.side_effect = asyncio.TimeoutError
        self.worker(5, "LiveBot", owner=7)
        self.worker(6, "livebot")
        self.worker(7, "OtherBot", polling=True)
        self.worker(8, None)
        self.worker(9, "invalid:name")
        self.assertEqual(await workers.working_usernames(100), ["@LiveBot", "@OtherBot"])
        self.paid.assert_awaited_once()
        stopped.get_me.assert_not_awaited()
        nonpayer.get_me.assert_not_awaited()

    async def test_free_mode_and_early_stop(self):
        access.premium_required = False
        self.worker(10, "FirstBot", owner=20)
        second = self.worker(11, "ExtraBot", owner=20)
        self.assertEqual(await workers.working_usernames(1), ["@FirstBot"])
        self.paid.assert_not_awaited()
        second.get_me.assert_not_awaited()


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_bulk_subscription_read_excludes_expired(self):
        sb = MagicMock()
        rows = [{"user_id": 1, "expires_at": None},
                {"user_id": 2, "expires_at": "2000-01-01T00:00:00Z"},
                {"user_id": 3, "expires_at": "2099-01-01T00:00:00+00:00"}]
        sb.table().select().eq().order().range().execute = AsyncMock(return_value=SimpleNamespace(data=rows))
        sb.reset_mock()
        with patch("db.get_client", return_value=sb):
            self.assertEqual(await premium.paid_user_ids(), {1, 3})
        sb.table().select().eq.assert_called_once_with("status", "paid")


class AdminListTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot("555:test")
        self.addAsyncCleanup(self.bot.session.close)
        self.enterContext(patch.object(main, "ADMIN_IDS", {9}))
        self.enterContext(patch.object(access, "ADMINS", {9}))
        self.enterContext(patch.object(access, "premium_required", False))
        self.enterContext(patch("main._cached_is_banned", return_value=False))
        self.enterContext(patch("main._cached_setting", return_value="off"))
        self.scan = self.enterContext(patch("worker_manager.working_usernames"))
        self.calls = self.enterContext(patch.object(Bot, "__call__", new_callable=AsyncMock))
        self.calls.return_value = Message(message_id=2, date=1, chat={"id": 9, "type": "private"}).as_(self.bot)
        await self.send("/admin")

    async def send(self, text, uid=9, group=False):
        user = {"id": uid, "first_name": "Test", "is_bot": False}
        msg = {"message_id": 1, "date": 1, "from": user, "text": text,
               "chat": {"id": -23 if group else uid, "type": "group" if group else "private"}}
        event = {"message": msg}
        if text.startswith("adm:"):
            event = {"callback_query": {"id": "cb", "from": user, "message": msg,
                                        "data": text, "chat_instance": "1"}}
        self.calls.reset_mock()
        await main.dp.feed_update(self.bot, Update.model_validate({"update_id": 7, **event}))
        return self.calls.await_args.args[0]

    async def test_100_long_names_one_copyable_block(self):
        names = [f"@{'x'*26}{i:03}Bot" for i in range(100)]
        self.scan.return_value = names
        self.assertIn("adm:working", str(self.calls.await_args.args[0].reply_markup))
        await self.send("adm:working")
        msg = await self.send("100")
        self.scan.assert_awaited_once_with(100)
        self.assertEqual(msg.text, '<pre><code class="language-text">' + "\n".join(names) + "</code></pre>")
        self.assertLess(len(msg.text), 4096)
        self.assertFalse(any(b.copy_text for row in msg.reply_markup.inline_keyboard for b in row))

    async def test_input_and_short_list_copy_button(self):
        await self.send("adm:working")
        for value in ["0", "abc", "-5", "2.5"]:
            self.assertIn("positive", (await self.send(value)).text)
        self.scan.assert_not_awaited()
        self.scan.return_value = ["@FirstBot", "@SecondBot"]
        msg = await self.send("100")
        self.assertIn("2 of 100", self.calls.await_args_list[1].args[0].text)
        button = msg.reply_markup.inline_keyboard[0][0]
        self.assertEqual(button.copy_text.text, "@FirstBot\n@SecondBot")

    async def test_privacy_and_no_results(self):
        for action in ("adm:working", "adm:working:1"):
            self.assertTrue((await self.send(action, uid=19)).show_alert)
            self.assertTrue((await self.send(action, group=True)).show_alert)
        self.scan.assert_not_awaited()
        await self.send("adm:working")
        self.scan.return_value = []
        self.assertIn("0 of 10", (await self.send("10")).text)

    async def test_large_list_text_file_and_pages(self):
        names = [f"@TestWorker{i}Bot" for i in range(1501)]
        self.scan.return_value = names
        await self.send("adm:working")
        await self.send("1501")
        docs = [c.args[0] for c in self.calls.await_args_list if isinstance(c.args[0], SendDocument)]
        self.assertEqual(docs[0].document.data.decode().splitlines(), names)
        pages = main._worker_list_pages(names)
        self.assertTrue(all(len(p) <= 4000 for p in pages))
        self.assertEqual("\n".join(pages).splitlines(), names)
        self.assertEqual((await self.send("adm:working:1")).text, main._worker_block(pages[1]))
        self.scan.assert_awaited_once()
