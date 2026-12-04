import asyncio
import html
import os
import random
import re
from typing import Optional, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
import phonenumbers
from phonenumbers import PhoneNumberFormat, geocoder
import requests

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")

# Optional: Set your own fresh Truecaller cookie & proxy via environment variables
TC_COOKIE = os.getenv("TC_COOKIE", "")
PROXY_URL = os.getenv("PROXY_URL", "")  # e.g. http://user:pass@ip:port or socks5://...

USER_AGENTS = [
    "Mozilla/5.0 (Linux; Android 14; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 12; V2027 Build/SP1A.210812.003) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/155.0.8059.43 Mobile Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
]


def parse_phone(raw_phone: str) -> Optional[Tuple[str, str, str, str]]:
    clean = raw_phone.strip()
    if not clean:
        return None
    if not clean.startswith("+"):
        clean = "+" + clean[2:] if clean.startswith("00") else "+" + clean

    try:
        parsed = phonenumbers.parse(clean, None)
        if phonenumbers.is_possible_number(parsed) and phonenumbers.is_valid_number(parsed):
            iso_code = (phonenumbers.region_code_for_number(parsed) or "").lower()
            e164 = phonenumbers.format_number(parsed, PhoneNumberFormat.E164)
            national_fmt = phonenumbers.format_number(parsed, PhoneNumberFormat.NATIONAL)
            national_digits = re.sub(r"\D", "", national_fmt)
            region_name = geocoder.description_for_number(parsed, "en") or "Unknown"
            if iso_code and national_digits:
                return e164, iso_code, national_digits, region_name
    except Exception:
        return None
    return None


def _sync_lookup(iso_code: str, national_digits: str, region_name: str) -> dict:
    url = f"https://www.truecaller.com/search/{iso_code}/{national_digits}"
    ua = random.choice(USER_AGENTS)
    is_mobile = "Mobile" in ua or "Android" in ua

    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "sec-ch-ua-mobile": "?1" if is_mobile else "?0",
        "sec-ch-ua-platform": '"Android"' if "Android" in ua else ('"iOS"' if "iPhone" in ua else '"Windows"'),
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "none",
        "sec-fetch-user": "?1",
        "Upgrade-Insecure-Requests": "1",
    }

    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None
    cookies = {"Cookie": TC_COOKIE} if TC_COOKIE else {}
    final_headers = {**headers, **cookies}

    try:
        resp = requests.get(url, headers=final_headers, proxies=proxies, timeout=20)
    except requests.RequestException as exc:
        return {"ok": False, "error": f"Network error: {exc}"}

    if resp.status_code == 403:
        return {"ok": False, "error": "Blocked (403) — Cloudflare protection or expired/missing session cookie."}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code} received from target."}

    html_text = resp.text

    name = None
    m_name = re.search(r'class=["\'][^"\']*break-all[^"\']*["\'][^>]*>\s*([^<]+?)\s*</div>', html_text, re.I)
    if m_name:
        cand = html.unescape(m_name.group(1).strip())
        if cand and not re.fullmatch(r"\+?[0-9\s\-]+", cand):
            name = cand

    if not name:
        m_fn = re.search(r"FN:\s*([^\r\n]+)", html_text, re.I)
        if m_fn:
            cand = html.unescape(m_fn.group(1).strip())
            if cand and not re.fullmatch(r"\+?[0-9\s\-]+", cand):
                name = cand

    carrier = None
    m_carrier = re.search(
        r"(?:M\s*-\s*|Carrier\s*:\s*)([^<>\n\r&]+?)(?:</(?:div|span|p)>|<br|Address|&quot;)",
        html_text,
        re.I,
    )
    if m_carrier:
        c_val = re.sub(r"<[^>]+>", "", m_carrier.group(1)).strip()
        c_val = re.sub(
            r"\s*(?:Digital\s+Communications\s+Ltd\.?|Axiata\s+Ltd\.?|Telecom\s+Ltd\.?|Bangladesh\s+Ltd\.?|Ltd\.?)\s*$",
            "",
            c_val,
            flags=re.I,
        ).strip()
        carrier = c_val or None

    address = region_name
    m_addr = re.search(
        r"(?:Address</div>\s*<div[^>]*>|<div[^>]*>Address</div>[^<]*<div[^>]*>)([^<]+)",
        html_text,
        re.I | re.U,
    )
    if m_addr:
        raw_addr = re.sub(r"<[^>]+>", "", m_addr.group(1)).strip()
        raw_addr = re.split(r"[\u2E33\u22C5\u00B7\u2022⸱·\-\–]", raw_addr)[0].strip()
        if raw_addr:
            address = raw_addr

    m_img = re.search(r'src="(https://images-[^"]+?truecallerstatic\.com/myview/[^"]+?)"', html_text, re.I)
    image = m_img.group(1) if m_img else None

    return {
        "ok": True,
        "name": name or "Not found",
        "carrier": carrier or "Unknown",
        "address": address,
        "image": image,
    }


async def lookup_phone(iso_code: str, national_digits: str, region_name: str) -> dict:
    return await asyncio.to_thread(_sync_lookup, iso_code, national_digits, region_name)


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    text = (
        "<b>Phone Lookup Bot</b>\n\n"
        "Send any phone number with country code (e.g. <code>+8801712345678</code>) "
        "or use <code>/lookup +8801712345678</code>."
    )
    await message.answer(text, parse_mode="HTML")


@dp.message(Command("lookup"))
async def cmd_lookup(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Usage: <code>/lookup +8801712345678</code>", parse_mode="HTML")
        return
    await handle_phone_query(message, parts[1])


@dp.message(F.text & ~F.text.startswith("/"))
async def handle_plain_text(message: Message) -> None:
    await handle_phone_query(message, message.text or "")


async def handle_phone_query(message: Message, raw_input: str) -> None:
    parsed = parse_phone(raw_input)
    if not parsed:
        await message.answer(
            "❌ Invalid phone number. Include country code, e.g. <code>+8801712345678</code>.",
            parse_mode="HTML",
        )
        return

    e164, iso_code, national_digits, region_name = parsed
    status_msg = await message.answer(f"⏳ Checking <code>{html.escape(e164)}</code>...", parse_mode="HTML")

    res = await lookup_phone(iso_code, national_digits, region_name)
    if not res["ok"]:
        await status_msg.edit_text(
            f"⚠️ <b>Lookup Failed</b>\n"
            f"<b>Number:</b> <code>{html.escape(e164)}</code>\n"
            f"<b>Reason:</b> {html.escape(res['error'])}",
            parse_mode="HTML",
        )
        return

    reply = (
        f"<b>🔎 Lookup Result</b>\n"
        f"<b>Number:</b> <code>{html.escape(e164)}</code>\n"
        f"<b>Country:</b> <code>{html.escape(iso_code.upper())}</code>\n"
        f"<b>Name:</b> <code>{html.escape(res['name'])}</code>\n"
        f"<b>Carrier:</b> <code>{html.escape(res['carrier'])}</code>\n"
        f"<b>Location:</b> <code>{html.escape(res['address'])}</code>"
    )
    if res["image"]:
        reply += f"\n<b>Avatar:</b> <a href=\"{html.escape(res['image'])}\">View Photo</a>"

    await status_msg.edit_text(reply, parse_mode="HTML", disable_web_page_preview=True)


async def main() -> None:
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("Please set BOT_TOKEN environment variable before running.")
    bot = Bot(token=BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
