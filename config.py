"""
Config file
------------
MAIN_BOT_TOKEN = wahi bot jisse user baat karega (Add Bot / My Bots waala bot)
Isko BotFather se banayein aur token yahan paste karein, ya environment variable
MAIN_BOT_TOKEN set kar dein.

Database: ab is project me SQLite ki jagah **Supabase** (hosted Postgres) use
hota hai. Supabase project banayein (supabase.com -> New Project), phir
Project Settings -> API se apna Project URL aur "service_role" secret key
copy karke neeche daal dein (ya environment variables se set karein).

⚠️ SUPABASE_KEY hamesha "service_role" key honi chahiye (anon key nahi),
kyunki bot server-side se chalta hai aur usse har table par full read/write
access chahiye hota hai. service_role key kabhi bhi client-side / frontend
code me use na karein — sirf is jaise trusted server par.

Tables banane ke liye is project ke saath diya gaya `supabase_schema.sql`
file apne Supabase project ke SQL Editor me copy-paste karke run kar dein.
"""

import os

BOT_NAME = "Reaction Bot Pro"

# Required main bot. Also handles Premium checkout in single-bot mode.
MAIN_BOT_TOKEN = os.getenv("MAIN_BOT_TOKEN", "PASTE_YOUR_OLD_BOT_TOKEN_HERE")
# Optional second manager for old-to-new migration on the same Render service.
NEW_BOT_TOKEN = os.getenv("NEW_BOT_TOKEN", "").strip()

# ---------- Supabase ----------
SUPABASE_URL = os.getenv("SUPABASE_URL", "PASTE_YOUR_SUPABASE_PROJECT_URL_HERE")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "PASTE_YOUR_SUPABASE_SERVICE_ROLE_KEY_HERE")

# Telegram par allowed reaction emojis (ye Telegram ki official list hai,
# ismein se hi emoji use ho sakte hain — random custom emoji allowed nahi hai
# jab tak account/bot premium reaction support na ho)
DEFAULT_REACTIONS = ["👍", "🔥", "❤️", "🎉", "😍", "👏", "⚡", "💯"]

# Naya worker bot add hote hi jo /start welcome message use hoga (sirf
# Admin Panel -> Manage Worker Bots se customize ho sakta hai).
# {bot_name} placeholder automatically bot ke naam se replace ho jata hai.
DEFAULT_WELCOME_MESSAGE = (
    "✨ <b>{bot_name}</b> ✨\n\n"
    "🚀 I instantly add <b>automatic reactions</b> to every new post in your "
    "channel or group — completely hands-free.\n\n"
    "⚡ <b>Fast</b>  •  🎯 <b>Reliable</b>  •  🔒 <b>Secure</b>\n\n"
    "👇 Use the buttons below to add me to your channel or group, then grant "
    "me <b>admin</b> rights. I'll take care of the rest. 🔥"
)

# Telegram Premium "custom emoji" bhejne ke liye unka custom_emoji_id chahiye
# hota hai (sirf Premium account/emoji-pack se milta hai, khud se banaya
# nahi ja sakta). Agar aapke paas valid custom_emoji_id hain, unhe yahan
# "naam": "id" format me daal dein — worker bot welcome message me tab
# in premium emoji ko unicode emoji ki jagah use karega. Khaali chhod dein
# to normal unicode emoji hi use honge (jo already achhe se kaam karte hain).
CUSTOM_EMOJI_IDS = {
    # "sparkle": "5386367112797930156",
    # "fire": "5309941108538864728",
}

# Owner (aapka) Telegram user id. /admin command aur poora Admin Panel
# SIRF is/in user id(s) ke liye kaam karega. Apna Telegram user id pata
# karne ke liye @userinfobot ko /start karein, wahan se ID copy karke
# neeche daalein (ya Railway env var ADMIN_USER_ID me daalein).
#
# ⚠️ SECURITY: Admin IDs set na hone par admin panel fail-closed rahega
# (kisi ko bhi access nahi milega). Production se pehle apni ID set karein.
#
# Do tarike se set kar sakte hain:
#   1) Railway/Environment variable: ADMIN_USER_ID = 123456789 (RECOMMENDED)
#   2) Seedha yahan code me: ADMIN_USER_ID = 123456789 (quotes ke bina)
_env_admin_id = os.getenv("ADMIN_USER_ID")
ADMIN_USER_ID = int(_env_admin_id) if _env_admin_id else None  # example: 123456789

# Agar ek se zyada admins chahiye, unki IDs comma-separated env var
# ADMIN_USER_IDS me dein (jaise "123456789,987654321"), ya neeche list me
# daal dein. ADMIN_USER_ID upar wala bhi automatically is list me shaamil
# ho jata hai.
_env_admin_ids = os.getenv("ADMIN_USER_IDS", "")
ADMIN_USER_IDS = (
    [int(x.strip()) for x in _env_admin_ids.split(",") if x.strip()]
    if _env_admin_ids
    else [
        # 123456789,
        # 987654321,
    ]
)

# Broadcast bhejte waqt har message ke beech kitna delay (seconds) rakhna
# hai — Telegram ke flood/rate limits se bachne ke liye. Bahut chhota
# rakhoge to bot temporarily block ho sakta hai bahut saare users hone par.
BROADCAST_DELAY_SECONDS = 0.05

# Support button me default dikhne wala contact username. Admin isse
# /admin panel se kabhi bhi edit kar sakta hai (DB me save ho jata hai).
DEFAULT_SUPPORT_USERNAME = "@YourSupportUsername"

# Scheduled broadcasts ko har kitne seconds me check karna hai (kya koi
# schedule time aa chuka hai jise ab bhejna hai).
SCHEDULE_CHECK_INTERVAL_SECONDS = 30

# Jab Admin Panel se "Maintenance Mode" ON kiya jata hai, tab non-admin
# users ko ye message dikhta hai (admins ke liye bot normal kaam karta
# rehta hai, taaki admin test kar sake).
DEFAULT_MAINTENANCE_MESSAGE = (
    "🛠️ <b>Scheduled Maintenance</b>\n\n"
    "We are currently rolling out improvements to give you a better "
    "experience. Please check back shortly. Thank you for your patience. 🙏"
)


# =====================================================================
#  REFER & EARN
# =====================================================================
# Har QUALIFIED referral par referrer ko itne rupees wallet me milte hain.
# (Qualified ka matlab neeche REFERRAL_QUALIFY_EVENT se decide hota hai.)
# Admin Panel -> "Refer & Earn" se ye amounts live badal sakte ho (DB me
# save hote hain), ye sirf starting default hain.
REFERRAL_REWARD_INR = float(os.getenv("REFERRAL_REWARD_INR", "2"))

# Itna balance hone par hi withdrawal request ho sakti hai.
MIN_WITHDRAW_INR = float(os.getenv("MIN_WITHDRAW_INR", "30"))

# Referral kab "qualify" hota hai aur reward kab milta hai:
#   "bot_added" (RECOMMENDED) — referred user apna pehla worker bot add kare.
#                               Fake / khali accounts se bachata hai.
#   "start"                   — referred user main bot /start kare (aur
#                               force-join ho to wo bhi complete kare).
REFERRAL_QUALIFY_EVENT = os.getenv("REFERRAL_QUALIFY_EVENT", "bot_added").strip().lower()
