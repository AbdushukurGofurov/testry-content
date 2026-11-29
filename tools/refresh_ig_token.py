"""Instagram tokenini yangilab, GitHub secret'ga (IG_ACCESS_TOKEN) qayta yozadi.

GitHub Actions'da haftada bir marta ishlaydi (.github/workflows/ig-token.yml).
Kerakli secrets: IG_ACCESS_TOKEN, GH_PAT (Secrets: write huquqli token),
xabar uchun TG_BOT_TOKEN va ADMIN_CHAT_ID (ixtiyoriy).
Token hech qayerga chop etilmaydi.
"""
import os
import subprocess
import sys

import requests


def notify(text):
    bot, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("ADMIN_CHAT_ID", "").strip()
    if bot and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{bot}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=30)
        except requests.RequestException:
            pass
    print(text)


def main():
    if not os.environ.get("GH_TOKEN", "").strip():
        notify("⚠️ Instagram tokenini yangilash to'xtadi: GH_PAT secret qo'shilmagan.")
        sys.exit(1)

    old = os.environ["IG_ACCESS_TOKEN"].strip()
    r = requests.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": old}, timeout=60)
    data = r.json()
    new = data.get("access_token")
    if not new:
        err = data.get("error", {})
        msg = err.get("message", "noma'lum xato") if isinstance(err, dict) else str(err)
        notify(f"⚠️ Instagram tokenini yangilab bo'lmadi: {msg}\n"
               "Meta Developers'da yangi token olib, IG_ACCESS_TOKEN secret'ini yangilang.")
        sys.exit(1)

    print(f"::add-mask::{new}")
    subprocess.run(["gh", "secret", "set", "IG_ACCESS_TOKEN", "--repo", os.environ["GITHUB_REPOSITORY"]],
                   input=new, text=True, check=True)
    days = int(data.get("expires_in", 0)) // 86400
    notify(f"✅ Instagram tokeni yangilandi. Yana {days} kun amal qiladi.")


if __name__ == "__main__":
    main()
