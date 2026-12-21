# Reaction Bot Pro — Complete Integrated Upgrade

This package consolidates the previous incremental updates into one deployable project.

## Included

- Main bot and multiple worker bots using the existing Aiogram + Supabase architecture.
- Main welcome, Support, Instructions and About content editor with Telegram HTML formatting and valid custom emoji message entities.
- Welcome quick-link URL buttons.
- Main-menu builder: edit standard Unicode emoji, labels, row order and visibility while keeping stable action routing.
- Per-channel and per-group settings: enable/disable, custom reaction list, inherit global reactions and keyword Smart Mode.
- New and edited channel posts, plus new and edited group messages.
- Standard emoji and custom reaction ID tokens (`ce:<id>`), with fallback when Telegram rejects an invalid custom reaction.
- Reaction analytics: daily success/failure totals and success rate over the last 7 days.
- Worker health: last attempt, last success, latest error and consecutive failures.
- Owner health alerts after 3 consecutive reaction failures, rate-limited to one per chat per 30 minutes.
- Advanced admin panel with fail-closed admin authorization.

## Deploy once

1. Back up the currently deployed project and Supabase database.
2. Replace the project source with this package. Keep the existing host environment variables.
3. In Supabase SQL Editor, run the complete updated `supabase_schema.sql`. It is designed to be safely rerun for existing installations and creates the chat settings, analytics and health objects.
4. Set `MAIN_BOT_TOKEN`, `SUPABASE_URL`, `SUPABASE_KEY` (service-role key, server-side only), and `ADMIN_USER_ID` in the hosting environment. Optional additional admins go in `ADMIN_USER_IDS` as comma-separated numeric Telegram IDs.
5. Install dependencies with `pip install -r requirements.txt` and restart/redeploy the service.
6. Open `/admin` and use **Reaction Analytics & Health**, **Bot Content & Messages**, and **Main Menu Builder**.
7. Add each worker bot to its channel/group with permission to change reactions. For ordinary group messages, configure BotFather privacy mode appropriately or promote the worker bot as admin.

## Important Telegram limitations

- Reply-keyboard buttons only accept text labels and Unicode emoji; they cannot carry Telegram Premium Custom Emoji entities. Message bodies support valid `tg-emoji` entities where Telegram accepts them.
- A custom emoji ID used in message text is not necessarily an allowed reaction ID. Telegram chat settings and bot permissions determine whether a reaction is accepted.
- A worker can only DM its owner with health alerts after that owner has opened `/start` in the worker bot.
- Analytics start accumulating after this upgraded code and SQL are deployed; historical reaction counts cannot be reconstructed.

## Validation performed

- Python bytecode compilation for `main.py`, `db.py`, `worker_manager.py`, `ui.py`, and `config.py`.
- Static checks for analytics event calls, admin dashboard callback, and schema objects.
- ZIP integrity check on the final archive.

A live Telegram/Supabase integration test requires the deployment's real tokens, network and database; it is not claimed by this package.
