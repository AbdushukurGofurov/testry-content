"""Testry kontent boti.

GitHub Actions har 10 daqiqada ishga tushiradi. Har safar:
  1. Telegram'dan yangi xabarlarni o'qiydi (Tasdiqlash / Rad etish tugmalari, izohlar, /start).
  2. queue/ dagi yangi postlarni adminga ko'rib chiqish uchun yuboradi.
  3. Tasdiqlangan va vaqti kelgan postlarni kanalga chiqaradi.
Holat state/ papkasida saqlanadi va Actions uni omborga qaytarib yozadi.

Post tuzilmasi: queue/<post_id>/post.json
{
  "platform": "telegram" | "instagram",
  "scheduled_at": "2026-12-01T09:00",      # Toshkent vaqti
  "type": "text" | "photo" | "album" | "video" | "poll",
  "text": "...",                            # post matni / caption
  "media": ["1.png", "2.png"],              # shu papkadagi fayllar
  "poll": {"question": "...", "options": ["...", "..."]}
}
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time

import io

import requests
from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
QUEUE = ROOT / "queue"
STATE_DIR = ROOT / "state"
STATE_FILE = STATE_DIR / "status.json"
CONFIG = json.loads((ROOT / "bot" / "config.json").read_text(encoding="utf-8"))

TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"
TZ = dt.timezone(dt.timedelta(hours=5))  # Asia/Tashkent
REVIEW_HOUR = int(CONFIG.get("review_hour", 7))  # har kuni shu soatda tasdiqlash

STATUS_UZ = {
    "review": "Tasdiqlashda",
    "approved": "Tasdiqlandi",
    "rejected": "Rad etildi (izoh kutilmoqda)",
    "needs_rework": "Qayta tayyorlanmoqda",
    "published": "Chop etildi",
    "waiting_instagram": "Instagram ulanishini kutmoqda",
    "error": "Xato",
}


def now():
    return dt.datetime.now(TZ)


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"offset": 0, "admin_chat_id": None, "posts": {}}


def save_state(state):
    STATE_DIR.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def tg(method, files=None, **params):
    for k, v in list(params.items()):
        if isinstance(v, (dict, list)):
            params[k] = json.dumps(v, ensure_ascii=False)
    r = requests.post(f"{API}/{method}", data=params, files=files, timeout=(20, 300))
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data.get('description')}")
    return data["result"]


def answer_cb(cq_id, text):
    """Tugma bosilganiga javob. Kechikkan bo'lsa Telegram rad etadi — bu muhim emas."""
    try:
        tg("answerCallbackQuery", callback_query_id=cq_id, text=text)
    except Exception:  # noqa: BLE001
        pass


def media_file(path):
    """PNG rasmni yengil JPEG'ga aylantiradi (Telegram'ga tez yuklanishi uchun)."""
    path = pathlib.Path(path)
    if path.suffix.lower() == ".png":
        buf = io.BytesIO()
        Image.open(path).convert("RGB").save(buf, "JPEG", quality=90)
        buf.seek(0)
        return (path.stem + ".jpg", buf)
    return (path.name, open(path, "rb"))


def admin_id(state):
    return os.environ.get("ADMIN_CHAT_ID", "").strip() or state.get("admin_chat_id")


# ---------- yuborish (adminga ham, kanalga ham bir xil) ----------

def send_post(chat_id, post, folder, caption_extra="", reply_markup=None):
    """Postni chat_id ga yuboradi. Oxirgi yuborilgan xabar id sini qaytaradi."""
    text = post.get("text", "")
    if caption_extra:
        text = f"{caption_extra}\n\n{text}" if text else caption_extra
    kind = post.get("type", "text")
    media = [folder / m for m in post.get("media", [])]
    extra = {"reply_markup": reply_markup} if reply_markup else {}

    if kind == "poll":
        p = post["poll"]
        if caption_extra:
            tg("sendMessage", chat_id=chat_id, text=caption_extra)
        msg = tg("sendPoll", chat_id=chat_id, question=p["question"], options=p["options"],
                 is_anonymous=True, **extra)
        return msg["message_id"]

    if kind == "photo":
        msg = tg("sendPhoto", files={"photo": media_file(media[0])}, chat_id=chat_id,
                 caption=text[:1024], parse_mode="HTML", **extra)
        if len(text) > 1024:
            msg = tg("sendMessage", chat_id=chat_id, text=text[1024:], parse_mode="HTML")
        return msg["message_id"]

    if kind == "video":
        with open(media[0], "rb") as f:
            msg = tg("sendVideo", files={"video": f}, chat_id=chat_id, caption=text[:1024],
                     parse_mode="HTML", supports_streaming=True, **extra)
        return msg["message_id"]

    if kind == "album":
        files, group = {}, []
        for i, m in enumerate(media[:10]):
            key = f"f{i}"
            files[key] = media_file(m)
            item = {"type": "video" if m.suffix == ".mp4" else "photo", "media": f"attach://{key}"}
            if i == 0:
                item["caption"] = text[:1024]
                item["parse_mode"] = "HTML"
            group.append(item)
        try:
            msgs = tg("sendMediaGroup", files=files, chat_id=chat_id, media=group)
        finally:
            for _, f in files.values():
                f.close()
        last = msgs[-1]["message_id"]
        if reply_markup:  # albomga tugma biriktirib bo'lmaydi — alohida xabar
            last = tg("sendMessage", chat_id=chat_id, text="Shu postni tasdiqlaysizmi?",
                      reply_markup=reply_markup)["message_id"]
        return last

    msg = tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
             disable_web_page_preview=True, **extra)
    return msg["message_id"]


def review_keyboard(post_id, version=1):
    return {"inline_keyboard": [[
        {"text": "✅ Tasdiqlash", "callback_data": f"ok:{post_id}:{version}"},
        {"text": "❌ Rad etish", "callback_data": f"no:{post_id}:{version}"},
    ]]}


# ---------- 1. yangi xabarlarni o'qish ----------

def handle_updates(state, wait=0):
    updates = tg("getUpdates", offset=state.get("offset", 0), timeout=wait,
                 allowed_updates=["message", "callback_query"])
    admin = admin_id(state)
    for u in updates:
        state["offset"] = u["update_id"] + 1

        if "callback_query" in u:
            cq = u["callback_query"]
            if str(cq["from"]["id"]) != str(admin):
                answer_cb(cq["id"], "Ruxsat yo'q")
                continue
            parts = cq["data"].split(":")
            action = parts[0]
            if action in ("ok", "no"):
                post_id = parts[1]
                pressed_ver = int(parts[2]) if len(parts) > 2 else None
            else:
                post_id, pressed_ver = parts[-1], None
            info = state["posts"].setdefault(post_id, {})
            if pressed_ver is not None and info.get("version") and pressed_ver != info.get("version"):
                answer_cb(cq["id"], "Bu eski variant. Eng oxirgi variantdagi tugmani bosing.")
                tg("sendMessage", chat_id=admin,
                   text=f"ℹ️ {post_id}: siz {pressed_ver}-variantni bosdingiz, hozirgisi — "
                        f"{info.get('version')}-variant. Eng oxirgi xabardagi tugmani bosing.")
                continue
            if action == "ok":
                info["status"] = "approved"
                info["approved_at"] = now().isoformat(timespec="minutes")
                answer_cb(cq["id"], "Tasdiqlandi ✅")
                when = info.get("scheduled_at", "")
                late = when and dt.datetime.fromisoformat(when).replace(tzinfo=TZ) <= now()
                tg("sendMessage", chat_id=admin,
                   text=f"✅ Tasdiqlandi: {post_id}\n" + ("Vaqti o'tgan — hozir chiqadi." if late
                                                          else f"Belgilangan vaqtda chiqadi: {when.replace('T', ' ')}"))
            elif action == "no":
                info["status"] = "rejected"
                answer_cb(cq["id"], "Rad etildi")
                tg("sendMessage", chat_id=admin,
                   text=f"❌ {post_id}\nNimasi yoqmadi? Tanlang:",
                   reply_markup={"inline_keyboard": [
                       [{"text": "📝 Matni", "callback_data": f"p:matn:{post_id}"},
                        {"text": "🖼 Rasmi / dizayni", "callback_data": f"p:rasm:{post_id}"}],
                       [{"text": "🎯 Mavzusi", "callback_data": f"p:mavzu:{post_id}"},
                        {"text": "🔁 Hammasi", "callback_data": f"p:hammasi:{post_id}"}]]})
            elif action == "p":
                part = parts[1]
                info["reject_part"] = part
                answer_cb(cq["id"], "Tushunarli")
                hint = {"matn": "qaysi gap yoki ohang yoqmadi, nima qo'shilsin/olib tashlansin",
                        "rasm": "rang, poza, yozuv, joylashuv — nimasi o'zgarsin",
                        "mavzu": "qaysi mavzu yoki burchak kerak",
                        "hammasi": "postni qanday ko'rmoqchisiz"}.get(part, "")
                m = tg("sendMessage", chat_id=admin,
                       text=f"Aniq nima o'zgarsin? ({hint})\nShu xabarga javob qilib yozing.",
                       reply_markup={"force_reply": True})
                info["feedback_prompt_id"] = m["message_id"]
                state["awaiting_feedback"] = post_id
            continue

        msg = u.get("message")
        if not msg:
            continue
        chat_id = msg["chat"]["id"]
        text = msg.get("text", "")

        if text.startswith("/start"):
            if not admin:
                state["admin_chat_id"] = chat_id
                admin = chat_id
                tg("sendMessage", chat_id=chat_id,
                   text="Salom! Siz Testry kontent botining admini sifatida belgilandingiz. "
                        "Har kuni tayyor postlar shu yerga tasdiqlash uchun keladi.")
            elif str(chat_id) == str(admin):
                tg("sendMessage", chat_id=chat_id, text="Bot ishlayapti. Yangi postlar shu yerga keladi.")
            continue

        if str(chat_id) != str(admin):
            continue

        # Rad etilgan postga izoh (reply orqali yoki oxirgi so'ralgan postga)
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        target = None
        for pid, info in state["posts"].items():
            if reply_to and reply_to in (info.get("feedback_prompt_id"), info.get("review_message_id")):
                target = pid
        if not target and not text.startswith("/"):
            target = state.get("awaiting_feedback")
        if text == "/holat":
            send_status(state, chat_id)
        elif target:
            info = state["posts"][target]
            info.setdefault("feedback", []).append(
                {"part": info.get("reject_part", "hammasi"), "text": text, "at": now().isoformat(timespec="minutes")})
            info["status"] = "needs_rework"
            state["awaiting_feedback"] = None
            tg("sendMessage", chat_id=chat_id,
               text=f"📝 Qabul qildim ({target}).\nIzohingiz: «{text[:200]}»\n"
                    f"Yangi variant {next_rework_text()} tayyorlanib, shu yerga keladi.")


def next_rework_text():
    """Keyingi qayta tayyorlash vaqti (config.json -> rework_times)."""
    times = sorted(CONFIG.get("rework_times", ["15:38"]))
    n = now()
    for t in times:
        h, m = map(int, t.split(":"))
        cand = n.replace(hour=h, minute=m, second=0, microsecond=0)
        if cand > n:
            return f"bugun soat {t} da"
    return f"ertaga soat {times[0]} da"


def send_status(state, chat_id):
    lines = []
    for pid, info in sorted(state["posts"].items()):
        lines.append(f"{pid} — {STATUS_UZ.get(info.get('status'), info.get('status'))}")
    tg("sendMessage", chat_id=chat_id, text="\n".join(lines[-40:]) or "Navbat bo'sh.")


# ---------- 2. yangi postlarni tasdiqqa yuborish ----------

def send_new_for_review(state):
    admin = admin_id(state)
    if not admin:
        return
    for folder in sorted(p for p in QUEUE.glob("*") if (p / "post.json").exists()):
        post_id = folder.name
        info = state["posts"].get(post_id, {})
        post = json.loads((folder / "post.json").read_text(encoding="utf-8"))
        version = post.get("version", 1)
        # Ertalabki tasdiqlash: o'sha kunning postlari faqat soat REVIEW_HOUR dan keyin yuboriladi
        when_s = post.get("scheduled_at", "")
        if when_s:
            day = dt.datetime.fromisoformat(when_s).date()
            review_from = dt.datetime.combine(day, dt.time(REVIEW_HOUR, 0), tzinfo=TZ)
            if now() < review_from:
                continue
            key = day.isoformat()
            if key not in state.setdefault("morning_sent", {}):
                todays = sorted(f.name for f in QUEUE.glob(f"{key}_*") if (f / "post.json").exists())
                state["morning_sent"][key] = True
                tg("sendMessage", chat_id=admin,
                   text=f"☀️ Xayrli tong! Bugungi postlar ({len(todays)} ta) tasdiqlash uchun keladi:\n" +
                        "\n".join("• " + t for t in todays))
        if info.get("status") in ("review", "approved", "published") and info.get("version") == version:
            continue
        if info.get("status") in ("rejected", "needs_rework") and info.get("version") == version:
            continue
        if info.get("status") == "error" and info.get("approved_at") and info.get("version") == version:
            continue  # tasdiqlangan, lekin chiqarishda xato — qayta tasdiqqa yubormaymiz
            continue  # yangi versiya kelishini kutamiz
        when = post.get("scheduled_at", "")
        head = (f"🆕 Tasdiqlash uchun: {post_id}\n"
                f"📍 {post.get('platform', '').capitalize()} · {post.get('format', post.get('type'))} · {when.replace('T', ' ')}")
        try:
            mid = send_post(admin, post, folder, caption_extra=head, reply_markup=review_keyboard(post_id, version))
            state["posts"][post_id] = {"status": "review", "version": version, "scheduled_at": when,
                                       "platform": post.get("platform"), "review_message_id": mid,
                                       "feedback": info.get("feedback", [])}
            if version > 1:
                tg("sendMessage", chat_id=admin, text=f"🔁 Bu {post_id} ning {version}-varianti (izohingiz bo'yicha).")
        except Exception as e:  # noqa: BLE001
            state["posts"][post_id] = {**info, "status": "error", "error": str(e), "version": version}
            tg("sendMessage", chat_id=admin, text=f"⚠️ {post_id} ni yuborishda xato: {e}")


# ---------- 3. vaqti kelgan postlarni chiqarish ----------

def remind_pending(state):
    """Tasdiqlanmagan postlar: vaqtidan 1 soat oldin eslatma, vaqti o'tsa xabar. Bunday post chiqmaydi."""
    admin = admin_id(state)
    if not admin:
        return
    for post_id, info in state["posts"].items():
        if info.get("status") not in ("review", "rejected", "needs_rework") or not info.get("scheduled_at"):
            continue
        when = dt.datetime.fromisoformat(info["scheduled_at"]).replace(tzinfo=TZ)
        left = (when - now()).total_seconds() / 60
        if 0 < left <= 60 and not info.get("reminded"):
            info["reminded"] = True
            tg("sendMessage", chat_id=admin,
               text=f"⏰ {post_id} {int(left)} daqiqadan keyin chiqishi kerak, lekin hali tasdiqlanmagan. "
                    "Tasdiqlamasangiz, chiqmaydi.")
        elif left <= 0 and not info.get("missed_notice"):
            info["missed_notice"] = True
            tg("sendMessage", chat_id=admin,
               text=f"⌛ {post_id} vaqtida chiqmadi — tasdiqlanmagan edi. "
                    "Tasdiqlasangiz, darhol chiqadi.")


def publish_due(state):
    admin = admin_id(state)
    for post_id, info in state["posts"].items():
        if info.get("status") not in ("approved", "waiting_instagram"):
            continue
        when = dt.datetime.fromisoformat(info["scheduled_at"]).replace(tzinfo=TZ)
        if when > now():
            continue
        folder = QUEUE / post_id
        post = json.loads((folder / "post.json").read_text(encoding="utf-8"))
        try:
            if post.get("platform") == "instagram":
                if not os.environ.get("IG_ACCESS_TOKEN"):
                    # Instagram ulanmagan: tayyor postni adminga yuboramiz, o'zi joylaydi
                    if admin:
                        send_post(admin, {**post, "text": ""}, folder,
                                  caption_extra="📲 Instagram ulanmagan (IG_ACCESS_TOKEN yo'q), shuning uchun qo'lda joylang: fayllarni saqlang, matn keyingi xabarda.")
                        tg("sendMessage", chat_id=admin, text=post.get("text", ""))
                    info["status"] = "published"
                    info["published_at"] = now().isoformat(timespec="minutes")
                    info["manual"] = True
                    continue
                import instagram  # noqa: PLC0415
                instagram.publish(post, folder)
            else:
                send_post(CONFIG["telegram_channel"], post, folder)
            info["status"] = "published"
            info["published_at"] = now().isoformat(timespec="minutes")
            if admin:
                tg("sendMessage", chat_id=admin, text=f"📤 Chop etildi: {post_id}")
        except Exception as e:  # noqa: BLE001
            info["status"] = "error"
            info["error"] = str(e)
            info["last_error"] = str(e)
            if admin:
                tg("sendMessage", chat_id=admin, text=f"⚠️ {post_id} ni chiqarishda xato: {e}")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def sync_state(state):
    """Holatni saqlab, omborga yozadi; yangi postlarni (queue/) tortib oladi."""
    save_state(state)
    git("add", "state")
    if git("diff", "--cached", "--quiet").returncode != 0:
        git("commit", "-qm", "Bot holati yangilandi [skip ci]")
    git("pull", "--rebase", "-q")
    git("push", "-q")


def check_instagram(state):
    """Kuniga bir marta Instagram ulanishini tekshiradi va natijani adminga aytadi."""
    admin = admin_id(state)
    today = now().date().isoformat()
    if not admin or state.get("ig_checked") == today:
        return
    state["ig_checked"] = today
    if not os.environ.get("IG_ACCESS_TOKEN", "").strip():
        print("Instagram: IG_ACCESS_TOKEN yo'q")
        state["ig_ok"] = False
        tg("sendMessage", chat_id=admin, text=(
            "⚠️ Instagram avtomatik yuklash o'chiq: GitHub Secrets'da IG_ACCESS_TOKEN topilmadi.\n"
            "Ombor → Settings → Secrets and variables → Actions → Repository secrets bo'limiga "
            "aynan shu nom bilan qo'shing. Ungacha Instagram postlari sizga qo'lda joylash uchun yuboriladi."))
        return
    try:
        import instagram  # noqa: PLC0415
        me = instagram._call("GET", instagram._uid(), fields="username")  # har ikkala token turida ishlaydi
        print(f"Instagram: ulangan @{me.get('username')}")
        if not state.get("ig_ok"):
            tg("sendMessage", chat_id=admin, text=f"✅ Instagram ulandi: @{me.get('username')}. Postlar endi avtomatik chiqadi.")
        state["ig_ok"] = True
    except Exception as e:  # noqa: BLE001
        print(f"Instagram: {e}")
        state["ig_ok"] = False
        tg("sendMessage", chat_id=admin, text=f"⚠️ Instagram tokeni ishlamayapti: {e}\nTokenni yangilab, IG_ACCESS_TOKEN secret'ini almashtiring.")


def apply_control(state):
    """control/republish.json dagi postlarni qayta chop etishga qo'yadi (bir martalik buyruq)."""
    f = ROOT / "control" / "republish.json"
    if not f.exists():
        return
    ids = json.loads(f.read_text(encoding="utf-8"))
    admin = admin_id(state)
    for pid in ids:
        info = state["posts"].get(pid)
        if info:
            info["status"] = "approved"
            info.setdefault("approved_at", now().isoformat(timespec="minutes"))
            info.pop("manual", None)
            info.pop("error", None)
            if admin:
                tg("sendMessage", chat_id=admin, text=f"🔁 {pid} qayta chop etishga qo'yildi.")
    f.unlink()
    git("add", "-A", "control")


def run_once(state, wait=0):
    for step in (apply_control, lambda st: handle_updates(st, wait), check_instagram, send_new_for_review, remind_pending, publish_due):
        try:
            step(state)
        except Exception as e:  # noqa: BLE001
            print(f"xato: {e}")


def main():
    if not TOKEN:
        print("TG_BOT_TOKEN topilmadi — GitHub Secrets'ga qo'shing.")
        sys.exit(0)
    loop_minutes = float(os.environ.get("LOOP_MINUTES", "0") or 0)
    state = load_state()
    if loop_minutes <= 0:
        try:
            run_once(state)
        finally:
            save_state(state)
        return
    # Doimiy rejim: tugmalarga darhol javob, har daqiqada yangi postlarni tekshirish
    end = time.time() + loop_minutes * 60
    last_sync = 0
    while time.time() < end:
        before = json.dumps(state, sort_keys=True)
        try:
            handle_updates(state, wait=25)
        except Exception as e:  # noqa: BLE001
            print(f"updates: {e}")
            time.sleep(5)
        changed = json.dumps(state, sort_keys=True) != before
        if changed or time.time() - last_sync > 60:
            git("pull", "--rebase", "-q")
            run_once(state)
            sync_state(state)
            last_sync = time.time()
    sync_state(state)


if __name__ == "__main__":
    main()
