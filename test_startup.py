"""Run manager startup with real aiogram bot objects and no external traffic."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import main


class StartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(main, "MAIN_BOT_TOKEN", "123:test"))
        self.enterContext(patch.object(main, "NEW_BOT_TOKEN", ""))
        self.enterContext(patch.object(main, "OLD_BOT_ID", None))
        self.enterContext(patch.object(main, "_workers_boot_task", None))
        for name in ("_start_healthcheck_server", "db.init_db", "_get_menu_config",
                     "worker_manager.keepalive_loop", "worker_manager.start_all_saved_workers"):
            self.enterContext(patch("main." + name))
        self.broadcast = self.enterContext(patch("main.scheduled_broadcast_worker"))
        self.initialize = self.enterContext(patch("main.access.initialize"))
        self.monitor = self.enterContext(patch("main.access.monitor"))
        self.notify = self.enterContext(patch("main.access.notify_existing"))
        self.poll = self.enterContext(patch.object(main.dp, "start_polling"))
        self.me = self.enterContext(patch.object(main.Bot, "get_me"))
        self.webhook = self.enterContext(patch.object(main.Bot, "delete_webhook"))
        self.primary = SimpleNamespace(id=123, username="PrimaryBot")
        self.secondary = SimpleNamespace(id=456, username="SecondBot")

    async def test_only_main_token(self):
        self.me.return_value = self.primary
        await main.main()
        await asyncio.sleep(0)
        self.assertIsNone(main.OLD_BOT_ID)
        self.initialize.assert_awaited_once_with("PrimaryBot")
        self.webhook.assert_awaited_once_with(drop_pending_updates=False)
        (bot,) = self.poll.await_args.args
        self.assertEqual(bot.id, 123)
        self.broadcast.assert_awaited_once_with(bot)
        self.monitor.assert_awaited_once_with(bot)
        self.notify.assert_awaited_once_with(bot)

    async def test_two_distinct_managers(self):
        self.me.side_effect = [self.primary, self.secondary]
        with patch.object(main, "NEW_BOT_TOKEN", "456:test"):
            await main.main()
            await asyncio.sleep(0)
        self.assertEqual(main.OLD_BOT_ID, 123)
        self.initialize.assert_awaited_once_with("SecondBot")
        self.assertEqual(self.webhook.await_count, 2)
        old, new = self.poll.await_args.args
        self.assertEqual((old.id, new.id), (123, 456))
        self.broadcast.assert_awaited_once_with(old)
        self.monitor.assert_awaited_once_with(new, old)
        self.notify.assert_awaited_once_with(new, old)

    async def test_reject_bad_configuration_before_workers_start(self):
        for key, value in [("MAIN_BOT_TOKEN", ""), ("NEW_BOT_TOKEN", "123:test"),
                           ("NEW_BOT_TOKEN", "invalid")]:
            with self.subTest(key=key, value=value), patch.object(main, key, value):
                with self.assertRaisesRegex(RuntimeError, key):
                    await main.main()
        self.me.assert_not_awaited()
        self.poll.assert_not_awaited()
        self.notify.assert_not_awaited()
        main.worker_manager.start_all_saved_workers.assert_not_awaited()

    async def test_two_tokens_for_one_account_are_rejected(self):
        self.me.return_value = self.primary
        with patch.object(main, "NEW_BOT_TOKEN", "123:other"):
            with self.assertRaisesRegex(RuntimeError, "different bots"):
                await main.main()
        self.poll.assert_not_awaited()
        self.notify.assert_not_awaited()
