"""Private Telegram editor for the shared Premium offer."""
import html

from aiogram import F
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup

import access
import premium
import supporters
from ui import IKB


class Editor(StatesGroup):
    draft = State()
    entering = State()


FIELDS = {
    "inr": "Send the Razorpay UPI QR price in INR, for example <code>49</code>.",
    "usdt": "Send the Binance Pay price in USDT, for example <code>1.50</code>.",
    "term": ("Choose a preset or send a custom duration. Examples include <code>12 hours</code>, "
             "<code>15 days</code>, <code>2 weeks</code>, <code>3 months</code> and <code>1 year</code>. "
             "Months and years follow the calendar."),
    "button": "Send the new payment button text on one line (up to 40 characters). "
              "The default is <i>Get Access</i>. Commands and payment actions stay the same.",
    "notice": "Send the Premium introduction in plain text (up to 1,500 characters).",
    "thanks": "Send the thank-you message in plain text (up to 500 characters).",
}
PRESETS = ("lifetime", "1m", "3m", "6m", "1y")


def button(text, action):
    return IKB(text=text, callback_data="adm:premium:" + action)


def panel(config, changes):
    options = premium.plans(config)
    required = changes.get("required", access.premium_required)
    mode = "🟢 Premium ON · Payment required" if required else "🔴 Premium OFF · Free access"
    label = "After saving · " if "required" in changes else ""
    text = ["💎 <b>Premium settings</b>", "", f"{label}<b>{mode}</b>"]
    if not required:
        text.append("Main and worker bots are free. New payments and Premium notices are paused.")
    text.append(f"Access duration · <b>{premium.term_label(config['term'])}</b>")
    text.append(f"Payment button · {html.escape(access.button_text(config))}")
    toggles = []
    for name, (key, currency, _, _) in premium.PROVIDERS.items():
        enabled = config[key + "_enabled"] == "on"
        status = "Off" if not enabled else ("Ready" if name in options else "Check credentials or price")
        text.append(f"{name} · <b>{html.escape(config[key])} {currency}</b> · {status}")
        toggles.append(button(f"{'Disable' if enabled else 'Enable'} {name}", "toggle:" + key))
    if required and not options:
        text.append("\n⚠️ No payment method is available. Unpaid users will remain locked out.")
    text.append("\nExisting purchases keep their expiry dates. Pending payments are still verified.")
    rows = [
        [button("✏️ INR price", "inr"), button("✏️ USDT price", "usdt")],
        [button("📅 Access duration", "term")],
        toggles,
        [button("✏️ Payment button text", "button")],
        [button("✏️ Premium notice", "notice"), button("✏️ Thank-you", "thanks")],
        [button("👁 Preview messages", "preview")],
        [supporters.directory_button()],
    ]
    if premium.legacy_schema:
        rows = []
        text.append("Update the Premium plan editor schema to edit prices and plans.")
    toggle = (button("🔴 Turn Premium OFF", "require:off") if required
              else button("🟢 Turn Premium ON", "require:on"))
    rows.insert(0, [toggle])
    if changes:
        text.append("\n<b>Unsaved changes</b> · Select Save changes to apply.")
        rows.append([button("✅ Save changes", "save"), button("Discard", "discard")])
    rows.append([IKB(text="🔙 Admin home", callback_data="adm:home")])
    return "\n".join(text), InlineKeyboardMarkup(inline_keyboard=rows)


def field_keyboard(field):
    rows = []
    if field == "term":
        choices = [button(premium.term_label(key), "choose:" + key) for key in PRESETS]
        rows.extend([choices[:2], choices[2:]])
    if field in ("notice", "thanks", "button"):
        rows.append([button("Restore default", "reset:" + field)])
    rows.append([button("🔙 Back", "back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def validate(field, value):
    if field in ("inr", "usdt"):
        return premium.price(value)
    if field == "term":
        return premium.parse_term(value)
    value = value.strip()
    if field == "button" and len(value.splitlines()) > 1:
        raise ValueError("Please send the button text on a single line.")
    limit = {"notice": 1500, "thanks": 500, "button": 40}[field]
    if not value or len(value) > limit:
        raise ValueError(f"Send between 1 and {limit} characters.")
    return value


async def show(message, state, changes, *, edit=True):
    await state.set_state(Editor.draft)
    await state.set_data({"changes": changes})
    text, markup = panel({**await premium.settings(), **changes}, changes)
    send = message.edit_text if edit else message.answer
    await send(text, reply_markup=markup)


async def handle(callback, state):
    if (callback.from_user.id not in access.ADMINS or callback.message.chat.type != "private"
            or callback.message.chat.id != callback.from_user.id):
        return await callback.answer("Use an administrator’s private chat.", show_alert=True)
    action = callback.data.removeprefix("adm:premium").lstrip(":")
    if premium.legacy_schema and action not in ("", "require:on", "require:off", "save", "discard"):
        return await callback.answer("Update the Premium plan editor schema first.", show_alert=True)
    if not action:
        await callback.answer()
        return await show(callback.message, state, {})
    if await state.get_state() not in (Editor.draft.state, Editor.entering.state):
        return await callback.answer("Reopen Premium settings from /admin.", show_alert=True)
    changes = dict((await state.get_data())["changes"])
    if action in FIELDS:
        await state.set_state(Editor.entering)
        await state.update_data(field=action)
        await callback.answer()
        return await callback.message.edit_text(FIELDS[action], reply_markup=field_keyboard(action))
    if action == "sample":
        return await callback.answer("Preview only. No payment will be created.")
    if action == "preview":
        config = {**await premium.settings(), **changes}
        text = (access.notice(config) + "\n\n<b>After payment</b>\n" +
                "<i>" + html.escape(config["thanks"] or access.DEFAULT_THANKS) + "</i>" +
                "\n\nThe bot adds the access status and expiry automatically.")
        await state.set_state(Editor.draft)
        await callback.answer()
        return await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[button(access.button_text(config), "sample")], [button("🔙 Back", "back")]]))
    op, _, value = action.partition(":")
    if op == "require" and value in ("on", "off"):
        if (value == "on") == access.premium_required:
            changes.pop("required", None)
        else:
            changes["required"] = value == "on"
    elif op == "choose" and value in PRESETS:
        changes["term"] = value
    elif op == "toggle" and value in ("inr", "usdt"):
        key = value + "_enabled"
        config = {**await premium.settings(), **changes}
        changes[key] = "off" if config[key] == "on" else "on"
    elif op == "reset" and value in ("notice", "thanks", "button"):
        changes[value] = ""
    elif action == "save" and changes:
        required = changes.pop("required", None)
        try:
            if changes:
                await premium.save_settings(changes)
            if required is not None:
                await access.set_requirement(required)
        except Exception:
            return await callback.answer("Could not save all changes. Reopen Premium settings to check.", show_alert=True)
        changes = {}
    elif action == "discard":
        changes = {}
    elif action != "back":
        return await callback.answer("Reopen Premium settings from /admin.")
    await callback.answer("Premium settings saved." if action == "save" else None)
    await show(callback.message, state, changes)


async def receive(message, state):
    if message.from_user.id not in access.ADMINS or message.chat.type != "private":
        return
    data = await state.get_data()
    field = data["field"]
    try:
        value = validate(field, message.text)
    except ValueError as exc:
        return await message.answer(str(exc), reply_markup=field_keyboard(field))
    await show(message, state, {**data["changes"], field: value}, edit=False)


async def show_supporters(callback):
    await supporters.handle(callback, access.ADMINS)


def register(dp):
    dp.callback_query.register(show_supporters, F.data.startswith("adm:supporters"))
    dp.callback_query.register(handle, F.data.startswith("adm:premium"))
    dp.message.register(receive, Editor.entering, F.text, ~F.text.startswith("/"))
