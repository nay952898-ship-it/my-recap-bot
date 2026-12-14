import os
import re
import uuid
import asyncio
import subprocess
import threading
from flask import Flask
import telebot
from google import genai
import yt_dlp
import edge_tts

BOT_TOKEN = os.environ.get("BOT_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

bot = telebot.TeleBot(BOT_TOKEN)
client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

# မြန်မာ AI အသံ ရွေးချယ်ရန် (မိန်းကလေးအသံ: my-MM-NilarNeural | ယောက်ျားလေးအသံ: my-MM-ThihaNeural)
BURMESE_VOICE = "my-MM-NilarNeural"

@app.route('/')
def home():
    return "Auto Video Recap Bot is running!"

def download_video_and_info(url, output_path):
    ydl_opts = {
        'format': 'bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best',
        'outtmpl': output_path,
        'quiet': True,
        'no_warnings': True,
        'merge_output_format': 'mp4',
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = info.get('title', '')
        description = info.get('description', '')[:1500]
        return f"Title: {title}\nDescription: {description}"

async def generate_tts(text, audio_path):
    communicate = edge_tts.Communicate(text, BURMESE_VOICE, rate="+5%")
    await communicate.save(audio_path)

def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return float(result.stdout.strip())

def merge_video_audio(video_path, audio_path, final_path):
    audio_dur = get_duration(audio_path)
    # မူရင်းအသံဖြုတ်ပြီး မြန်မာအသံထည့်မည် (ဗီဒီယိုတိုနေရင် Loop ပတ်ပြီး အသံအရှည်အတိုင်း ဖြတ်မည်)
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1",
        "-i", video_path,
        "-i", audio_path,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "28",
        "-c:a", "aac",
        "-b:a", "128k",
        "-t", str(audio_dur),
        final_path
    ]
    subprocess.run(cmd, check=True)

@bot.message_handler(commands=['start'])
def send_welcome(message):
    bot.reply_to(
        message,
        "မင်္ဂလာပါ! Recap ဗီဒီယို အပြီးအစီး လုပ်ချင်တဲ့ YouTube Shorts / TikTok / Bilibili Link ကို ပို့ပေးလိုက်ပါ။\n"
        "(မှတ်ချက်- ၂ မိနစ်အောက် ဗီဒီယိုတိုများ အကောင်းဆုံး အလုပ်လုပ်ပါတယ်။)"
    )

@bot.message_handler(func=lambda message: True)
def handle_video_request(message):
    raw_text = message.text.strip()
    url_match = re.search(r'https?://[^\s]+', raw_text)

    if not url_match:
        bot.reply_to(message, "ကျေးဇူးပြုပြီး Video Link (http/https) ပါအောင် ပို့ပေးပါ။")
        return

    clean_url = url_match.group(0)
    job_id = str(uuid.uuid4())[:8]
    raw_video = f"/tmp/raw_{job_id}.mp4"
    tts_audio = f"/tmp/voice_{job_id}.mp3"
    final_video = f"/tmp/final_{job_id}.mp4"

    status_msg = bot.reply_to(message, "⏳ ၁/၄ - ဗီဒီယို ဒေါင်းလုဒ်ဆွဲနေပါတယ်...")

    try:
        video_meta = download_video_and_info(clean_url, raw_video)

        bot.edit_message_text("✍️ ၂/၄ - Gemini AI နဲ့ မြန်မာ Recap စကားပြော Script ရေးနေပါတယ်...", message.chat.id, status_msg.message_id)

        prompt = f"""
        မင်းဟာ TikTok နဲ့ YouTube Shorts အတွက် လူကြိုက်များတဲ့ Movie/Drama Recap နောက်ခံစကားပြော (Voiceover) ရေးပေးရမယ့်သူ ဖြစ်တယ်။
        အောက်ပါ ဗီဒီယို အချက်အလက်ပေါ် မူတည်ပြီး အသံထွက်ဖတ်ဖို့ သီးသန့် မြန်မာစကားပြော Script တစ်ပုဒ်တည်းကိုပဲ ရေးပေးပါ။

        User Text: {raw_text}
        Video Info: {video_meta}

        အရေးကြီး စည်းကမ်းချက်များ:
        - Hook (စိတ်ဝင်စားစရာ အစပျိုးစကား) နဲ့ စပြီး ဇာတ်လမ်းအကျဉ်းကို စိတ်လှုပ်ရှားဖွယ် ပြောပြပါ။
        - စာလုံးရေ ၂၅၀ မှ ၃၅၀ ကြား (၁ မိနစ်ခွဲစာခန့်) ပဲ ရေးပါ။
        - ခေါင်းစဉ်တွေ၊ Bullet point တွေ၊ Emoji တွေ၊ [Hook] ဆိုတဲ့ ကွင်းစကွင်းပိတ်တွေ လုံးဝ မထည့်ပါနဲ့။ အသံဖတ်မယ့် စာသားသက်သက်ပဲ ရေးပါ။
        """

        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=prompt,
        )
        script_text = response.text.strip()

        bot.edit_message_text("🎙️ ၃/၄ - မြန်မာ AI အသံသွင်းနေပါတယ်...", message.chat.id, status_msg.message_id)
        asyncio.run(generate_tts(script_text, tts_audio))

        bot.edit_message_text("🎬 ၄/၄ - ဗီဒီယိုနဲ့ မြန်မာအသံ တွဲဆက်နေပါတယ်...", message.chat.id, status_msg.message_id)
        merge_video_audio(raw_video, tts_audio, final_video)

        bot.edit_message_text("📤 ဗီဒီယို အပြီးသတ်ပါပြီ! Telegram ထဲ ပို့ပေးနေပါတယ်...", message.chat.id, status_msg.message_id)
        with open(final_video, 'rb') as video_file:
            bot.send_video(
                message.chat.id,
                video_file,
                caption=f"✅ ရေခဲ Recaps အဆင်သင့် ဗီဒီယို\n\n📝 Script:\n{script_text[:800]}"
            )
        bot.delete_message(message.chat.id, status_msg.message_id)

    except Exception as e:
        bot.edit_message_text(f"❌ Error တက်သွားပါတယ်: {str(e)}", message.chat.id, status_msg.message_id)

    finally:
        for f in [raw_video, tts_audio, final_video]:
            if os.path.exists(f):
                os.remove(f)

def run_bot():
    bot.infinity_polling()

if __name__ == "__main__":
    threading.Thread(target=run_bot).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
    
