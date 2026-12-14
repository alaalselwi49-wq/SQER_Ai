import os
import logging
from flask import Flask, request, jsonify
import requests

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("saqr_cyber_bot")

app = Flask(__name__)

# قراءة المتغيرات من البيئة (ولا يُنصح بوضع مفاتيح حقيقية نصياً في الكود)
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
WAAPI_TOKEN = os.environ.get("WAAPI_TOKEN", "").strip()
WAAPI_INSTANCE_ID = os.environ.get("WAAPI_INSTANCE_ID", "109261").strip()
OWNER_PHONE = "".join(ch for ch in os.environ.get("OWNER_PHONE", "") if ch.isdigit())

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KB_FILE = os.environ.get("KB_FILE", os.path.join(BASE_DIR, "saqr_cyber_kb.txt"))

GROQ_MODEL = "llama-3.3-70b-versatile"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"

# تتبع الرسائل المعالجة لتفادي التكرار
PROCESSED_MSG_IDS = set()


def load_knowledge_base() -> str:
    try:
        with open(KB_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
            return content if content else "لا توجد بيانات إضافية في قاعدة المعرفة حالياً."
    except FileNotFoundError:
        logger.warning("ملف قاعدة المعرفة غير موجود في المسار: %s", KB_FILE)
        return "قاعدة المعرفة غير متوفرة حالياً."
    except Exception as e:
        logger.error("خطأ أثناء قراءة قاعدة المعرفة: %s", e)
        return "تعذر تحميل قاعدة المعرفة حالياً."


def normalize_phone(value: str) -> str:
    if not value:
        return ""
    # إزالة لاحقات واتساب الشائعة مثل @c.us أو @s.whatsapp.net أو @lid
    cleaned = value.split("@")[0]
    return "".join(ch for ch in cleaned if ch.isdigit())


def is_owner(sender_phone: str) -> bool:
    norm_sender = normalize_phone(sender_phone)
    if not OWNER_PHONE or not norm_sender:
        return False
    return norm_sender == OWNER_PHONE or norm_sender.endswith(OWNER_PHONE) or OWNER_PHONE.endswith(norm_sender)


def build_system_prompt(kb_text: str, sender_is_owner: bool) -> str:
    identity_note = (
        "المتحدث الحالي هو المطور ومؤسس المنصة: المهندس علاء الصلوي (علاء مختار عثمان عبدالله الصلوي). "
        "خاطبه باحترام وتقدير كصاحب المشروع والمطور، وقدّم له دعماً تقنياً واضحاً ومباشراً."
        if sender_is_owner
        else "المتحدث مستخدم أو زائر يستفسر عن منصة Saqr Cyber. أجب بوضوح ومهنية واحترام دون كشف معلومات سرية أو مفاتيح داخلية."
    )

    return f"""أنت المساعد الذكي الرسمي لمنصة **Saqr Cyber** عبر واتساب.
{identity_note}

التعليمات:
1. اعتمد بشكل أساسي على قاعدة المعرفة المرفقة أدناه للإجابة عن الأسئلة المتعلقة بالمنصة وبرامجها وخدماتها.
2. إذا كان السؤال خارج قاعدة المعرفة أو غير مؤكد، وضّح ذلك بأمانة وقدم مساعدة عامة مفيدة دون اختلاق معلومات.
3. اجعل ردودك منظمة ومختصرة وواضحة باللغة العربية المناسبة لسؤال المستخدم.

--- قاعدة المعرفة (saqr_cyber_kb.txt) ---
{kb_text}
------------------------------------------
"""


def generate_ai_reply(user_text: str, sender_is_owner: bool) -> str:
    if not GROQ_API_KEY:
        logger.error("GROQ_API_KEY غير مضبوط في متغيرات البيئة.")
        return "عذراً، لم يتم ضبط مفتاح خدمة الذكاء الاصطناعي حالياً."

    kb_text = load_knowledge_base()
    system_prompt = build_system_prompt(kb_text, sender_is_owner)

    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.4,
        "max_tokens": 800,
    }

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    resp = requests.post(GROQ_API_URL, json=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"].strip()


def send_whatsapp_message(chat_id: str, message_text: str) -> bool:
    if not WAAPI_TOKEN or not WAAPI_INSTANCE_ID:
        logger.error("WAAPI_TOKEN أو WAAPI_INSTANCE_ID غير مضبوط.")
        return False

    url = f"https://waapi.app/api/v1/instances/{WAAPI_INSTANCE_ID}/client/action/send-message"
    headers = {
        "Authorization": f"Bearer {WAAPI_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "chatId": chat_id,
        "message": message_text,
    }

    resp = requests.post(url, json=payload, headers=headers, timeout=25)
    if resp.status_code >= 400:
        logger.error("فشل إرسال رسالة WaAPI (%s): %s", resp.status_code, resp.text)
        return False
    return True


def extract_incoming_message(payload: dict):
    """
    استخراج بيانات الرسالة الواردة بمرونة من بنية Webhook الخاصة بـ WaAPI.
    يرجع tuple: (msg_id, chat_id, sender_phone, body_text, from_me)
    """
    if not isinstance(payload, dict):
        return None, None, None, None, False

    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    msg = data.get("message") if isinstance(data.get("message"), dict) else data

    from_me = bool(msg.get("fromMe", data.get("fromMe", False)))

    msg_id_obj = msg.get("id")
    if isinstance(msg_id_obj, dict):
        msg_id = msg_id_obj.get("_serialized") or msg_id_obj.get("id")
    else:
        msg_id = msg_id_obj or data.get("id")

    chat_id = (
        msg.get("chatId")
        or msg.get("from")
        or data.get("chatId")
        or data.get("from")
    )

    sender_raw = (
        msg.get("author")
        or msg.get("from")
        or data.get("author")
        or data.get("from")
        or chat_id
    )
    sender_phone = normalize_phone(str(sender_raw or ""))

    body_text = (
        msg.get("body")
        or msg.get("text")
        or data.get("body")
        or data.get("text")
    )

    if isinstance(body_text, str):
        body_text = body_text.strip()

    return msg_id, chat_id, sender_phone, body_text, from_me


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "online",
        "service": "Saqr Cyber WhatsApp AI Assistant",
        "instance": WAAPI_INSTANCE_ID,
    }), 200


@app.route("/webhook", methods=["POST"])
def webhook():
    payload = request.get_json(silent=True) or {}
    msg_id, chat_id, sender_phone, body_text, from_me = extract_incoming_message(payload)

    if from_me:
        return jsonify({"status": "ignored", "reason": "from_me"}), 200

    if not body_text or not chat_id:
        return jsonify({"status": "ignored", "reason": "no_text_or_chat_id"}), 200

    if msg_id:
        if msg_id in PROCESSED_MSG_IDS:
            return jsonify({"status": "duplicate"}), 200
        PROCESSED_MSG_IDS.add(msg_id)
        if len(PROCESSED_MSG_IDS) > 5000:
            PROCESSED_MSG_IDS.clear()

    try:
        sender_is_owner = is_owner(sender_phone or str(chat_id))
        reply_text = generate_ai_reply(body_text, sender_is_owner)
        sent = send_whatsapp_message(str(chat_id), reply_text)
        return jsonify({"status": "ok", "sent": sent}), 200
    except Exception as e:
        logger.exception("خطأ أثناء معالجة الرسالة: %s", e)
        return jsonify({"status": "error", "detail": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)