import os
import threading
from flask import Flask
import telebot
from google import genai
import yt_dlp

BOT_TOKEN = os.environ.get("BOT_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

bot = telebot.TeleBot(BOT_TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

@app.route('/')
def home():
    return "Recap Bot is running!"

def extract_video_info(url):
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'writesubtitles': True,
        'writeautomaticsub': True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            title = info.get('title', 'No Title')
            description = info.get('description', '')[:1500]
            return f"Title: {title}\nDescription: {description}"
    except Exception as e:
        return f"Link: {url} (Metadata error: {str(e)})"

@bot.message_handler(commands=['start'])
def send_welcome(message):
    bot.reply_to(message, "မင်္ဂလာပါ! Recap လုပ်ချင်တဲ့ Video Link ကို ပို့ပေးလိုက်ပါ။")

@bot.message_handler(func=lambda message: True)
def handle_link(message):
    text = message.text.strip()
    if not text.startswith("http"):
        bot.reply_to(message, "ကျေးဇူးပြုပြီး မှန်ကန်တဲ့ Video Link (http/https) ပို့ပေးပါ။")
        return

    wait_msg = bot.reply_to(message, "⏳ ဗီဒီယို အချက်အလက်ယူပြီး Gemini AI နဲ့ Hook & Recap Script ရေးနေပါတယ်...")

    video_data = extract_video_info(text)

    prompt = f"""
    မင်းဟာ TikTok နဲ့ YouTube Shorts အတွက် လူကြိုက်များတဲ့ Movie/Drama Recap Script ရေးပေးရမယ့် ကျွမ်းကျင်သူ ဖြစ်တယ်။
    အောက်ပါ ဗီဒီယို အချက်အလက်တွေကို အခြေခံပြီး မြန်မာလို ဆွဲဆောင်မှုရှိတဲ့ Recap Script တစ်ခု ရေးပေးပါ။

    Video Info:
    {video_data}

    လိုအပ်ချက်များ:
    1. **Hook (ပထမ ၃ စက္ကန့်):** ကြည့်ရှုသူ မကျော်သွားအောင် အစပိုင်းမှာတင် စိတ်ဝင်စားစရာ စကားလုံး (၂ မျိုး ရွေးချယ်စရာပေးပါ)။
    2. **Recap Script (၁ မိနစ်ခွဲစာ):** အသံသွင်းဖတ်ရလွယ်ကူအောင် အတိုအရှည် မျှတပြီး စိတ်လှုပ်ရှားဖွယ် စကားပြောဟန် (မြန်မာစကားပြော) နဲ့ ရေးပါ။
    3. **Caption & Hashtags:** TikTok/YouTube တင်ဖို့ အဆင်သင့် Caption နဲ့ Hashtag ၅ ခု ထည့်ပေးပါ။
    """

    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
        )
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=wait_msg.message_id,
            text=response.text
        )
    except Exception as e:
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=wait_msg.message_id,
            text=f"❌ Error တက်သွားပါတယ်: {str(e)}"
        )

def run_bot():
    bot.infinity_polling()

if __name__ == "__main__":
    threading.Thread(target=run_bot).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
  
