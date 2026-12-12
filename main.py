import os
import re
import requests
from flask import Flask, request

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


def has_forbidden_links(text: str) -> bool:
    if not text:
        return False

    # چک کردن آیدی‌ها
    usernames = re.findall(r'@([a-zA-Z0-9_]{4,})', text)
    for u in usernames:
        if u.lower() != ALLOWED_USERNAME.lower():
            return True

    # چک کردن لینک‌ها
    urls = re.findall(r'(https?://[^\s]+|ble\.ir/[^\s]+)', text, re.IGNORECASE)
    for url in urls:
        if ALLOWED_JOIN not in url.lower() and ALLOWED_USERNAME not in url.lower():
            return True

    return False


@app.route("/", methods=["GET"])
def home():
    return "Bale Bot is running!", 200


@app.route("/webhook", methods=["POST"])
def webhook():
    update = request.get_json()

    if not update:
        return "ok", 200

    post = update.get("channel_post")
    if not post or post["chat"]["id"] != SOURCE_CHAT_ID:
        return "ok", 200

    original_text = post.get("text") or post.get("caption") or ""

    # اگر لینک یا آیدی غیرمجاز داشت، رد کن
    if has_forbidden_links(original_text):
        print(f"رد شد (لینک/آیدی غیرمجاز): {post['message_id']}")
        return "ok", 200

    cleaned = clean_text(original_text)

    # پیام متنی
    if "text" in post and not any(k in post for k in ["photo", "video", "document", "audio", "voice", "animation"]):
        if cleaned:
            requests.post(f"{API}/sendMessage", json={
                "chat_id": TARGET_CHAT_ID,
                "text": cleaned
            })
            print(f"متن کپی شد: {post['message_id']}")
    else:
        # پیام دارای رسانه
        payload = {
            "chat_id": TARGET_CHAT_ID,
            "from_chat_id": SOURCE_CHAT_ID,
            "message_id": post["message_id"]
        }
        if post.get("caption"):
            payload["caption"] = cleaned

        requests.post(f"{API}/copyMessage", json=payload)
        print(f"رسانه کپی شد: {post['message_id']}")

    return "ok", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
