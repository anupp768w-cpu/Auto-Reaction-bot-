# Reaction Bot Pro (Main + Worker Clones)

Ye system 2 tarah ke bots se milkar bana hai:

1. **Main Bot** — user isse baat karta hai (`➕ Add Worker Bot`,
   `📋 My Bots`, etc.)
2. **Worker Bots** — jitne bhi token add karoge, utne worker bots background
   me chalte hain aur apne-apne channel me naye post par automatic
   reaction (👍, 🔥, ❤️, etc.) laga dete hain.

Database ke liye **Supabase** (hosted Postgres) use hota hai — koi local
`.db` file nahi, data hamesha cloud me safe rehta hai.

## ✨ Naye Features (Advanced Admin Panel)

- ⏰ **Schedule Broadcast** — koi bhi message future date/time (ya
  `+30m` / `+2h` / `+1d` jaise relative time) par automatically bhejne
  ke liye schedule karo, background me khud-b-khud bhej diya jayega.
- 🗓️ **Scheduled Broadcasts list** — pending schedules dekho aur
  ek-click me cancel karo.
- 📋 **My Bots (self-service)** — har user apne khud ke worker bot ki
  Welcome Message / Reactions / Force-Join / Remove / Restart khud
  control kar sakta hai, admin ki zaroorat nahi.
- 🔄 **Restart Bot / Restart All Workers** — kisi ek ya saare workers
  ko ek click me restart karo.
- 🔍 **Find User** — kisi bhi Telegram ID ki puri profile (username,
  joined date, last seen, ban status) dekho, aur wahin se ban/unban
  karo.
- 📋 **Banned Users list** — sab banned users ek jagah, ek-click unban.
- 📥 **Export Users** — poori user list `.csv` file me download karo.
- 🌐 **Main Bot Force Join** — is (main) bot ke `/start` se pehle bhi
  channels join karwa sakte ho — worker bots ki tarah.
- 🔧 **Maintenance Mode** — ek toggle se pura bot temporarily band kar
  do (sirf admins use kar payenge), custom maintenance message ke saath.

## 1. Supabase setup (ek hi baar)

1. [supabase.com](https://supabase.com) par jaakar free account banayein
   aur **New Project** create karein.
2. Project ban jaane ke baad, is repo ki `supabase_schema.sql` file ka
   pura content copy karein, Supabase project ke left sidebar me
   **SQL Editor** kholein, paste karke **Run** dabayein. Isse ye tables aur
   Refer & Earn ke Postgres functions ban jayenge: `worker_bots`,
   `force_join_channels`, `settings`, `users`, `scheduled_broadcasts`,
   `main_force_join_channels`, `referral_earnings`, `withdrawals`, `worker_chat_settings`, `worker_reaction_daily`, `worker_health`.
   > ⚠️ Agar aap pehle se purana schema use kar rahe the, to poori
   > `supabase_schema.sql` dobara run kar do — sab `if not exists` /
   > `create or replace` hai, isliye safe hai. **Refer & Earn ke liye ye
   > zaroori hai** (naye `users` columns, worker chat settings, analytics/health tables aur RPC functions).
   > Purani `reseller_limits` / `reseller_clients` tables ab use nahi hoti;
   > chaho to schema file ke end me diye gaye commented `drop table` chala do.
3. **Project Settings → API** me jaayein aur copy karein:
   - **Project URL** → `SUPABASE_URL`
   - **service_role secret key** → `SUPABASE_KEY`
     (⚠️ anon/public key nahi — service_role key chahiye, kyunki bot
     server-side chalta hai)

## 2. Bot setup

```bash
pip install -r requirements.txt
```

`config.py` me apna **Main Bot Token** (BotFather se) aur Supabase details
daalein:

```python
MAIN_BOT_TOKEN = "BOT_TOKEN_FROM_BOTFATHER"
NEW_BOT_TOKEN = ""  # optional second bot
SUPABASE_URL = "https://xxxxxxxxxxxx.supabase.co"
SUPABASE_KEY = "eyJhbGciOi....."   # service_role key
```

ya environment variables se (recommended for production):

```bash
export MAIN_BOT_TOKEN="BOT_TOKEN_FROM_BOTFATHER"
export SUPABASE_URL="https://xxxxxxxxxxxx.supabase.co"
export SUPABASE_KEY="eyJhbGciOi....."
```

## 3. Run

```bash
python main.py
```

### Render deployment

For **one manager bot**, set `MAIN_BOT_TOKEN`, `SUPABASE_URL`, `SUPABASE_KEY`
(service role) and `ADMIN_USER_ID` in the Render Web Service. Leave
`NEW_BOT_TOKEN` unset or empty. The main bot handles Premium checkout,
worker links and scheduled broadcasts. Automatic old-to-new migration is
disabled. See [Premium setup](#required-premium-access) for SQL and payment keys.

For **two manager bots**, also set `NEW_BOT_TOKEN` to a different bot's token.
Use the same service and start command `python main.py` in either mode.

## 4. Kaise use karein

Main bot reply keyboard se chalta hai: `➕ Add Worker Bot`, `📋 My Bots`,
`🛠️ Support`, `ℹ️ How It Works` (aur admins ko ek extra `🛡️ Admin Panel`
button bhi dikhta hai).

1. `/start` bhejo, phir **➕ Add Worker Bot** dabao aur apna worker bot ka
   token bhejo (BotFather se banaya hua). **Koi bhi user apna khud ka
   worker bot add kar sakta hai** — admin hone ki zaroorat nahi.
2. Worker bot khud open karke `/start` karo — waha **📢 Add to Channel** /
   **👥 Add to Group** inline buttons milenge, tap karke seedha add ho jayega.
3. **📋 My Bots** se apne har worker bot ka:
   - **📝 Welcome Message**
   - **🔗 Force Join Channels**
   - **😀 Reactions**
   - **🔄 Restart Bot**
   - **🗑️ Remove Bot**

   khud customize kar sakte ho — bina admin ke, sirf apne hi bots ke liye.

4. **`/admin`** command (ya `🛡️ Admin Panel` button) bhejo — ye sirf
   `config.py` me set kiye gaye `ADMIN_USER_ID` / `ADMIN_USER_IDS` ke
   liye kaam karega. Ye ek **Advanced Admin Panel** kholta hai:

   - **📊 Statistics** — users, worker bots, running workers, pending
     scheduled broadcasts, maintenance status — sab ek jagah.
   - **📢 Broadcast Now** — turant sabhi users ko **text, photo, video,
     document, audio, GIF — kuch bhi** bhej sakte ho. Progress live
     update hota hai.
   - **⏰ Schedule Broadcast** — future date/time (ya `+30m` / `+2h` /
     `+1d` relative) par automatically bhejne ke liye message schedule
     karo. **🗓️ Scheduled Broadcasts** se pending schedules dekho/cancel
     karo.
   - **🤖 Manage Worker Bots** — **system ke saare** worker bots (kisi ne
     bhi banaye hon) yahan se manage ho sakte hain, saath me **🔄 Restart
     Bot** bhi. **🔄 Restart All Workers** se ek click me sab restart.
   - **🔍 Find User** — kisi bhi Telegram numeric ID ki puri profile
     (username, joined date, last seen, ban status) dekho aur wahin se
     ban/unban karo.
   - **📋 Banned Users** — sab banned users ek list me, ek-click unban.
   - **🚫 Ban User / ✅ Unban User** — direct numeric ID se block/unblock.
   - **📥 Export Users** — poori user list `.csv` file ke roop me
     download karo.
   - **🌐 Main Bot Force Join** — is main bot ke `/start` se pehle bhi
     channels join karwao.
   - **🔧 Maintenance Mode** — ek toggle se pura bot temporarily band
     karo (sirf admins use kar payenge).
   - **✏️ Support Username** — ye username `🛠️ Support` button dabane par
     sabko dikhta hai.

   > 🔒 Ek se zyada admins chahiye to `config.py` me `ADMIN_USER_IDS` list
   > me unki IDs daal do.

> Note: agar Telegram "select a chat" screen me admin rights auto-set
> nahi karta, to bot add hone ke baad channel/group settings me jaakar
> manually usse **admin** bana dena — reaction lagane aur force-join check
> ke liye ye zaroori hai.

> ⚠️ **Zaroori:** `/admin` command sabke liye open rahega jab tak aap
> `config.py` me apna `ADMIN_USER_ID` set nahi karte. Apna Telegram user id
> pata karne ke liye @userinfobot ko /start karein.
>
> ⚠️ **Common mistake jiski wajah se `/admin` kaam nahi karta:** ID ko
> quotes ke saath string bana dena, jaise `ADMIN_USER_ID = "123456789"`.
> Ye hamesha **number** hona chahiye, quotes ke bina:
> `ADMIN_USER_ID = 123456789`.

## Telegram Premium Emoji (optional)

Welcome message me agar aap real Telegram Premium custom emoji use karna
chahte hain, unka `custom_emoji_id` chahiye hota hai (sirf Premium account
se milta hai — khud se nahi bana sakte). `config.py` me `CUSTOM_EMOJI_IDS`
dictionary me apne IDs daal sakte hain. Bina Premium ke normal unicode
emoji (😀🔥❤️) already default welcome message me use ho rahe hain, jo
sabke liye kaam karte hain.

## Zaroori Notes

- Telegram Bot API me reaction lagane ke liye bot ko us chat/channel me
  **admin** hona zaroori hai.
- Sirf Telegram ki official reaction emoji list use ho sakti hai
  (custom/random emoji allowed nahi, jab tak Telegram khud support na kare).
- Data **Supabase** (hosted Postgres) me save hota hai, isliye server
  restart hone par bhi sab worker bots automatically wapas chalu ho
  jayenge, aur data kabhi local file me lock nahi rehta.
- Production me isse hosting ke liye VPS (Ubuntu) ya Railway/Render jaisi
  service par 24x7 chala sakte hain (`nohup python main.py &` ya systemd
  service bana kar).
- Agar bahut zyada worker bots (jaise 50+) ek saath chalane hain to har bot
  Telegram ke rate limits (per-second request limits) ka dhyan rakhega —
  isse zyada scale ke liye webhook-based architecture better hoga.

## File Structure

```
reaction_bot/
├── config.py            # tokens & settings
├── db.py                # Supabase (Postgres) storage layer
├── supabase_schema.sql  # run once in Supabase SQL Editor
├── worker_manager.py    # har worker bot ka reaction logic
├── main.py               # main bot jo commands handle karta hai
├── requirements.txt
└── README.md
```


---

## Unlimited worker bots (Webhook mode)

Render par `RENDER_EXTERNAL_URL` apne aap milta hai, isliye bot khud **webhook mode**
me chalta hai: ek hi shared handler hazaaron worker bots sambhalta hai (har bot ka
alag polling task nahi). Koi DB/table change nahi hai — purane users aur worker bots
jaise the waise hi rahenge.

Optional environment variables:

| Key | Matlab |
|---|---|
| `WEBHOOK_BASE_URL` | VPS par apna https domain (Render par zarurat nahi) |
| `WORKER_MODE` | `auto` (default) / `webhook` / `polling` |
| `WEBHOOK_SECRET` | webhook paths ke liye alag secret (na do to MAIN_BOT_TOKEN use hota hai) |
| `MAX_PARALLEL_UPDATES` | ek saath kitne updates process ho (default 150) |


---

## 💰 Refer & Earn (NEW — Reseller Program ki jagah)

Har user ko apna **referral link** milta hai (`💰 Refer & Earn` button):
`https://t.me/<main_bot>?start=ref_<user_id>`

**Kaise kaam karta hai**

1. Dost link se main bot `/start` karta hai (sirf **bilkul naya user** hi count
   hota hai — purana user kisi ke link se "refer" nahi ho sakta, aur khud ko
   refer karna block hai).
2. Jab wo **apna pehla worker bot add karta hai**, referrer ke wallet me reward
   aa jata hai aur referrer ko notification milta hai. (Ye rule env var
   `REFERRAL_QUALIFY_EVENT` se badal sakte ho: `bot_added` = pehla bot add
   karne par, `start` = sirf `/start` / force-join complete hone par.)
3. Har referred user ka reward **sirf ek baar** milta hai (database level par
   unique constraint) — dobara /start karne se double reward nahi hota.
4. Balance minimum tak pahunchte hi user **💸 Withdraw** dabake UPI ID bhejta
   hai. Poora balance withdrawal request me chala jata hai.
5. Admin ko request turant milti hai — **✅ Mark Paid** ya **❌ Reject & Refund**
   (reject par paisa wapas wallet me). User ko dono cases me message jata hai.

**Admin ke liye — `/admin` → 💰 Refer & Earn**

- 🎁 Reward per referral aur 🏧 Minimum withdrawal **live edit** karo
  (restart ki zaroorat nahi).
- Pure program ko ek click me **ON / OFF** karo.
- 💸 Pending Withdrawals list — har request par Paid / Reject buttons.
- Naye user ke notification me (agar wo kisi ke link se aaya) `Invited by`
  line bhi dikhti hai.

Optional environment variables:

| Key | Default | Matlab |
|---|---|---|
| `REFERRAL_REWARD_INR` | `2` | Har referral par reward (₹) — baad me admin panel se badal sakte ho |
| `MIN_WITHDRAW_INR` | `30` | Minimum withdrawal (₹) — baad me admin panel se badal sakte ho |
| `REFERRAL_QUALIFY_EVENT` | `bot_added` | `bot_added` ya `start` |

> ⚠️ `ADMIN_USER_ID` / `ADMIN_USER_IDS` set hona zaroori hai — withdrawal
> requests sirf in admins ko jati hain. Payout UPI se aap khud manually karte
> ho; bot sirf hisaab (wallet + requests) sambhalta hai.


---

## 🆓 Free hosting par 1000+ bots (zaroori)

- **Webhook mode hi use karo** — polling me har bot ka alag connection hota hai, 1000 bots par free RAM/CPU kam padti hai.
  Webhook mode apne aap on hota hai jab platform ka public https URL mile: Render (`RENDER_EXTERNAL_URL`),
  **Railway (`RAILWAY_PUBLIC_DOMAIN` — Settings → Networking → Generate Domain zaroor karo)**, Koyeb, Fly.io, HF Spaces, Heroku.
  Dusre host par `WEBHOOK_BASE_URL=https://your-domain` set karo.
- Startup log me `Worker mode: WEBHOOK` dikhna chahiye. Agar `POLLING` dikhe to URL set nahi hai.
- Render free sleep ho jata hai — bot khud ko har 10 min ping karta hai; saath me UptimeRobot se `https://your-app.onrender.com/` 5 min par ping karwa do.
- Admin panel me 🟢 Running ab tabhi dikhta hai jab webhook sach me set ho chuka ho; fail hone par bot khud retry karta rehta hai.
- 🔄 Restart All Workers ab parallel chalta hai (1000 bots ~ 1 min).


---

## 🎨 Coloured Broadcast Buttons + 🐣 New User Alerts (NEW)

**Broadcast me coloured buttons** — `📢 Broadcast Now` aur `⏰ Schedule Broadcast`
dono me ab message bhejne ke baad ek **"Add Buttons"** step aata hai (optional,
`⏭️ Skip Buttons` se skip kar sakte ho). Buttons is format me bhejo —
**ek line = ek row**, ek row me kai buttons `&&` se:

```
🚀 Join Channel | https://t.me/yourchannel | green
💬 Support | @yoursupport | blue && ❌ Close | https://example.com | red
```

- Colors: `green` (🟢), `blue` (🔵), `red` (🔴), `grey` (⚪). Color na likho to
  button ke emoji se auto-colour ho jata hai (same rule jo `ui.py` me hai).
- Link: `https://...`, `t.me/...` ya `@username` — sab chalega.
- Limit: max 8 rows, ek row me max 3 buttons.
- Confirm se pehle aapko **exact preview (buttons ke saath)** dikhta hai.
- Scheduled broadcast ke buttons DB me save hote hain, isliye time aane par
  wahi coloured buttons ke saath jate hain.

> ⚠️ Scheduled broadcast me buttons ke liye Supabase SQL Editor me ek baar ye
> line run karo (agar naya `supabase_schema.sql` poora run nahi kiya):
> `alter table scheduled_broadcasts add column if not exists buttons text;`
> Bina iske "Broadcast Now" aur bina-button wale schedules pehle jaise chalte
> rahenge — sirf button wala schedule save karte waqt error aayega.

**New user alert** — jab bhi koi **naya user main bot ko pehli baar `/start`**
karta hai, har admin (`ADMIN_USER_ID` / `ADMIN_USER_IDS`) ko ye message jata hai:

```
🐣 New user joined !!
Tapas (@hey_tapas01)
ID: 6620621535
```

Admin khud naya ho to usse alert nahi jata. Alert tabhi milega jab admin ne
main bot ko kam se kam ek baar `/start` kiya ho (Telegram ka rule).


## Admin Content Studio

The admin panel now includes **Bot Content & Messages** (`/admin` → `Bot Content & Messages`).
From there, an authorized admin can:
- Replace the main bot `/start` welcome message without editing source code.
- Preview the HTML-formatted message before saving.
- Reset the welcome message to the built-in default.
- Use Telegram HTML formatting (`b`, `i`, `u`, `s`, `code`, `pre`, links) and Telegram custom emoji entities (`tg-emoji` with an emoji ID).

The editor stores its value in the existing `settings` table under `main_welcome_message`; no additional SQL migration is required. Back up your Supabase database before deploying any code update.

## Premium Content Studio
Open `/admin` → `Bot Content & Messages` to edit the welcome, Support, Instructions and About pages. You can also configure up to eight welcome quick-link buttons, one per line as `Button label | https://example.com`. Send `none` to clear the links. Message bodies accept Telegram HTML formatting and valid `tg-emoji` entities; inline button labels use plain text/Unicode emoji.

### Main Menu Builder

Admins can open **Admin Panel → Main Menu Builder** to rename main-menu buttons, change their standard emoji, arrange buttons into rows 1–8, hide/show individual buttons, or reset defaults. The editor uses stable action IDs, so changing a displayed label does not change what the button does. Configuration is stored in the existing Supabase `settings` table under `main_menu_config`; no SQL migration is needed.

Editor line format: `action | emoji | button name | row | on/off`. Supported actions: `add`, `mybots`, `refer`, `support`, `guide`, `admin`. Reply-keyboard labels support normal Unicode emoji; Telegram does not support Premium Custom Emoji entities inside reply-keyboard button labels.


## Per-channel / per-group reaction controls

The complete `supabase_schema.sql` includes the chat settings table; run the full schema once. If you already ran an older schema, rerun the updated full file (all new objects use safe `if not exists` / `create or replace` statements).

After the worker bot receives a new channel post or group message, that chat appears in **My Bots → select worker → Channel & Group Settings**. Each chat can be paused/resumed, use Smart Mode, or have its own reaction list. Send `default` when asked for reactions to inherit the worker bot's global reaction list.

Smart Mode is a lightweight keyword matcher. It only chooses among the reactions configured for that chat (or inherited global list); it does not guarantee semantic understanding. Edited channel posts and edited group messages are also processed. The worker bot must have permission to change reactions, and Telegram privacy/admin settings must allow it to receive group messages.

## Premium Custom Emoji Reactions

You can now mix normal reactions with Telegram custom emoji reaction IDs in both bot-wide and per-chat settings. Enter custom IDs in this exact format: `ce:1234567890123456789` (replace the number with the actual ID). No SQL migration is needed. Telegram must permit that custom emoji as a reaction in the target chat; unsupported IDs safely fall back to 👍. 


## Reaction Analytics & Worker Health

The admin panel includes **Reaction Analytics & Health**. It reports successful and failed reaction attempts over the last 7 days, tracked chats, recent worker health and consecutive failures. Each worker also sends its owner a health alert after 3 consecutive reaction failures, throttled to one alert per chat every 30 minutes. Alerts can only be delivered if the owner has started that worker bot in a private chat.

Analytics writes are best-effort: a Supabase analytics outage will not stop reactions. Run the updated full `supabase_schema.sql` to create the daily aggregate and health tables and the atomic RPC function.

## Production security checklist

- Set `ADMIN_USER_ID` (and optionally `ADMIN_USER_IDS`) in your hosting environment. If unset, the admin panel is locked for everyone.
- Keep `SUPABASE_KEY` server-side only and use the service-role key only in the bot server environment. Never expose it in a frontend or public repository.
- Add worker bots as channel admins with permission to change reactions. In groups, disable BotFather privacy mode if the bot needs ordinary group messages; otherwise promote it to admin where appropriate.
- Telegram may reject custom reaction IDs or reactions disallowed by chat settings; the worker falls back to 👍 for invalid custom reaction IDs.
- Back up Supabase before replacing deployed code. Preserve your existing `.env` / host environment variables.

## Optional dual-bot deployment and migration

When a second token is set, both bots run in one Python process on Render.
- `MAIN_BOT_TOKEN` = old/legacy bot. Its `/start` sends the migration announcement when enabled.
- `NEW_BOT_TOKEN` = new Premium-owned bot. It runs the same upgraded reaction-bot application and does not show the migration notice.
- Both bots share the same Supabase database, worker-bot fleet, admin IDs, settings, users and features.

Set these Render Environment Variables in the one existing Web Service:
- `MAIN_BOT_TOKEN` — old bot token
- `NEW_BOT_TOKEN` — new bot token (must be different from the old token)
- `SUPABASE_URL` — Supabase project URL
- `SUPABASE_KEY` — Supabase service-role key
- `ADMIN_USER_ID` — your numeric Telegram user ID

Keep Build Command `pip install -r requirements.txt` and Start Command `python main.py`. Do not create a second Render service for the two manager bots. At startup, the app validates both tokens and logs the usernames of both bots. A duplicate or invalid second token stops startup. Leave the second token empty for single-bot mode.

Open `/admin` in the **old bot** → **Old → New Bot Migration**:
1. Set the public destination link (`https://t.me/YourNewBot`).
2. Edit the HTML-formatted announcement if desired.
3. Preview it.
4. Enable automatic announcement. Only the old bot sends this notice on `/start`.
5. Use **Send to All Existing Users** to broadcast through the old bot to stored, non-banned users. Blocked users cannot receive messages; failed deliveries are counted.

Both bots accept `/start` and run the existing reaction manager features. The new bot does not redirect users back to itself. No additional SQL migration is required for dual-token polling; retain and back up your existing Supabase database. Telegram polling is used for both manager bots, while worker bot webhooks/keepalive continue through the existing HTTP server.

## Admin controls for Premium and working bots

### Turn Premium off or on

In a private chat with a manager bot, open **/admin → Premium Settings**.
Choose **Turn Premium OFF → Save changes** to give users free access to the
main bot and workers. Choose **Turn Premium ON → Save changes** to restore
the payment requirement. **Discard** cancels the draft. Premium starts ON.

The two managers and all workers in the same process share the saved setting
immediately. The existing `settings` table stores `premium_required` across
restarts. Keep write access to this table restricted to the server role.
The **Admin settings permissions** section of `supabase_schema.sql` contains
the grants for installations that previously allowed public writes.

While Premium is OFF, workers can react for unpaid owners, subject to normal
chat settings and Telegram permissions. New checkouts and startup payment
notices stop. Already issued orders can still be verified. Existing paid terms
continue to run and keep their original expiry dates.

### List and copy working bot usernames

In **/admin → Working Worker Bots**, send a positive count such as `100`.
The private admin response shows how many bots qualified. Each username
appears on its own line with an **@**. Use the code block’s copy icon to copy
the list. Small lists also get a **Copy All** button, which Telegram limits to
256 characters. Longer lists that span messages include page controls and a
complete `working_bots.txt` file.

The check uses active Supabase workers, their running state, current owner
access, Telegram’s live bot identity and the configured webhook or polling
route. It skips duplicate usernames and unreachable bots. It sends no test
reactions and cannot guarantee permissions in a particular channel.

## Required Premium access

With Premium ON, one verified payment unlocks the selected term for the payer’s Telegram user ID
across the configured main bots and all workers. Admin accounts are exempt. Channel and
group reactions require an active worker owner. Unpaid visitors see the
Premium notice on /start. Workers direct checkout to the second manager when configured, otherwise to the main bot.
Use /premium to check access and /paysupport for payment help.

**Review before deployment.** Telegram [requires Stars for digital goods and
services sold inside bots](https://core.telegram.org/bots/payments-stars).
This implementation uses only third-party checkout. Using it for in-bot
digital access risks Telegram restrictions. Confirm applicable platform and
merchant terms before enabling it. There is no automatic migration of legacy
purchases or voluntary contributions.

### Setup

1. Apply the **Required Premium access** section at the end of
   `supabase_schema.sql` in Supabase before starting this revision. The
   backend requires a service-role key. Keep this key and merchant secrets
   in private server environment variables.
2. Set `ADMIN_USER_ID` and a working `support_username` in the admin panel.
   Configure one or both methods. Missing credential pairs hide that method.

| Method | Server credentials | Price |
| --- | --- | --- |
| Razorpay single-use UPI QR | `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` | `PREMIUM_INR` defaults to 49 |
| Binance Pay merchant checkout | `BINANCE_PAY_CERT_SN`, `BINANCE_PAY_SECRET` | `PREMIUM_USDT` defaults to 1 |

3. Use positive prices with at most two decimal places within each provider’s
   limits. Enable dynamic UPI QR codes on the Razorpay merchant account and
   order creation and query access for Binance Pay. Allow outbound HTTPS to
   api.razorpay.com and bpay.binanceapi.com. Keep the server clock synchronized
   for signed Binance Pay requests.
4. Run `python -B -m unittest` for offline tests. Use separate development bots,
   merchant test credentials where available, and an isolated Supabase project
   for integration testing. A verified test payment also grants access.
5. Run one instance of `python main.py`. **When Premium is ON and a payment method is configured,
   startup sends a Premium notice to existing unpaid, non-banned users.**
   Successfully delivered notices are recorded in `premium_notices`. If no
   provider is configured, new purchases and announcements are disabled.
   Unpaid users remain locked out while Premium is ON.

### Premium supporters and payment alerts

Open **/admin → 💛 Premium Supporters** in a private chat with a manager bot.
The list also opens from **Premium Settings** or a payment alert. It shows
each buyer once with their saved Telegram name, username when available,
user ID, latest verified purchase, plan, access status and payment count.
Use **Show active only** to hide expired or closed access. Older accounts
without a saved name can still be identified by their Telegram ID.

Payment alerts default to on for each configured admin. Use **My payment
alerts** in the list to switch your own alerts on or off. Send /start privately
to each configured manager bot so it can deliver messages. The bot that
verifies a payment sends one alert for the activation or renewal. Pending,
failed and repeated verification attempts do not trigger alerts. Older
purchases appear in the directory without sending retroactive alerts.
A failed Telegram delivery does not reverse access or remove the buyer from
the directory. This feature uses the existing Premium tables and settings.

### Edit Premium in Telegram

**Upgrading an existing Premium installation?** Run the **Premium plan editor**
section at the bottom of `supabase_schema.sql` in the Supabase SQL Editor and
restart the bot once. Existing lifetime purchases and pending checkouts keep
their original terms. Until this migration is applied, installations with
the previous lifetime schema can still toggle Premium. Other plan edits require the migration.

In a private chat with either main bot, open **/admin → Premium Settings**.
One offer applies to all users. Admins can edit both prices, enable or disable
each payment method, edit the introduction and thank-you text, preview the
messages, then select **Save changes** or **Discard**. Saved prices override
the environment defaults. Credentials stay on the server. Disabling both
payment methods pauses new sales while the access requirement stays in place.

**Payment button text** changes the default *Get Access* label on the main
and worker bots. Enter up to 40 characters on a single line, preview the
button, then save. Restore default resets the label. New messages use the
saved label. Existing Telegram messages keep their original buttons. The
button uses italic Unicode letters for English because Telegram inline
buttons do not support HTML. Commands and payment callbacks stay unchanged.
This uses the existing `settings` table and requires no new migration.

With both methods enabled, *Get Access* opens a choice between UPI QR and
Binance Pay. A single enabled method opens directly. For UPI, *Generating QR…*
is replaced by a plain black-and-white QR. The bot downloads the provider’s
image over HTTPS, validates the UPI amount and currency, and checks that the
new QR decodes to the original payment data. Price and instructions appear
in the caption. Allow the provider's image hosts (including rzp.io and
Razorpay subdomains) on restricted networks. If the QR cannot be verified or
displayed, /premium retries the existing pending order.

**Access duration** offers Lifetime, 1, 3 or 6 months, and 1 year. You can also
type a positive whole number with a unit, such as `12 hours`, `10 days`,
`2 weeks`, `5 months` or `2 years`. A month is a calendar month in UTC.
For instance, January 31 becomes February 28 or 29. Use `30 days` for a fixed
30-day term. Lifetime is the initial default.

Saved changes apply immediately to new orders. Old payment buttons with a
different price or duration require a fresh /premium request. Pending orders
retain the price and duration shown at checkout. Access starts when payment
is verified. The receipt and /premium show the expiry in UTC. Users can buy
again after expiry. There is no automatic charge or renewal.

### Verification

The bot reuses the same pending order until payment or provider-confirmed
expiry. Checkouts request a 30-minute lifetime. The user can tap **Check
payment** or wait for the background check (roughly every 30 seconds).
Pending orders survive restarts. Keep bot IDs and merchant accounts stable.
Razorpay requires a matching fixed QR and a captured INR payment. Binance Pay
requires a matching merchant order, prepay ID, amount, USDT currency and PAID
status. Screenshots and user-supplied transaction IDs never grant access.
Refunds and disputes after activation require manual review. To revoke access,
set the relevant paid order to closed after confirming the reversal with the
merchant. Worker owner status may be cached for up to 30 seconds.
