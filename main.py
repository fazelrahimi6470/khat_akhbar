import os
import re
import requests
from flask import Flask, request
import json

app = Flask(__name__)

TOKEN = os.getenv("BALE_TOKEN")
SOURCE_CHAT_ID = int(os.getenv("SOURCE_CHAT_ID"))
TARGET_CHAT_ID = int(os.getenv("TARGET_CHAT_ID"))

API = f"https://tapi.bale.ai/bot{TOKEN}"

ALLOWED_USERNAME = "akhbar_jange_keshvar"
ALLOWED_JOIN = "ble.ir/join/7zTig8JXgx"


def clean_text(text: str) -> str:
    if not text:
        return text
    patterns = [
        r'\n*\*?🌐\s*\[?@akhbar_jange_keshvar\]?\s*\(?ble\.ir/join/7zTig8JXgx\)?\*?\s*$',
        r'\n*🌐\s*@akhbar_jange_keshvar.*$',
        r'\n*\[@akhbar_jange_keshvar\].*$',
        r'\n*ble\.ir/join/7zTig8JXgx\s*$',
    ]
    for p in patterns:
        text = re.sub(p, '', text, flags=re.IGNORECASE | re.MULTILINE).strip()
    return text.strip()


@app.route("/", methods=["GET"])
def home():
    return "Bale Bot is running!", 200


@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json()

    # لاگ کامل آپدیت
    print("========== آپدیت جدید ==========")
    print(json.dumps(update, indent=2, ensure_ascii=False))
    print("================================")

    if not update:
        return "ok", 200

    # چک کردن channel_post
    post = update.get("channel_post")
    
    if not post:
        print("channel_post وجود ندارد")
        return "ok", 200

    print(f"آیدی چت پست: {post['chat']['id']}")
    print(f"آیدی منبع تنظیم‌شده: {SOURCE_CHAT_ID}")

    if post["chat"]["id"] != SOURCE_CHAT_ID:
        print("آیدی کانال منبع مطابقت ندارد")
        return "ok", 200

    original_text = post.get("text") or post.get("caption") or ""
    print(f"متن اصلی:\n{original_text}")

    cleaned = clean_text(original_text)
    print(f"متن تمیز شده:\n{cleaned}")

    # موقتاً فیلتر لینک رو برداشتم تا تست کنیم
    # if has_forbidden_links(original_text):
    #     print("رد شد به خاطر لینک غیرمجاز")
    #     return "ok", 200

    try:
        if "text" in post and not any(k in post for k in ["photo", "video", "document", "audio", "voice", "animation"]):
            if cleaned:
                r = requests.post(f"{API}/sendMessage", json={
                    "chat_id": TARGET_CHAT_ID,
                    "text": cleaned
                })
                print("نتیجه sendMessage:", r.text)
        else:
            payload = {
                "chat_id": TARGET_CHAT_ID,
                "from_chat_id": SOURCE_CHAT_ID,
                "message_id": post["message_id"]
            }
            if post.get("caption"):
                payload["caption"] = cleaned

            r = requests.post(f"{API}/copyMessage", json=payload)
            print("نتیجه copyMessage:", r.text)

    except Exception as e:
        print("خطا در ارسال:", str(e))

    return "ok", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
