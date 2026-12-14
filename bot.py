import os
import re
import time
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

# မြန်မာ AI အသံ (မိန်းကလေး: my-MM-NilarNeural | ယောက်ျားလေး: my-MM-ThihaNeural)
BURMESE_VOICE = "my-MM-NilarNeural"
WATERMARK_PATH = "/tmp/watermark.png"

@app.route('/')
def home():
    return "Auto Video Recap Bot (9:16 + Blur + Yellow MM Sub + Watermark) is running!"

def download_video_and_info(url, output_path):
    ydl_opts = {
        'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best',
        'outtmpl': output_path,
        'quiet': True,
        'no_warnings': True,
        'merge_output_format': 'mp4',
        'extractor_args': {
            'youtube': {
                'player_client': ['android', 'web']
            }
        }
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = info.get('title', '')
        description = info.get('description', '')[:1000]
        return f"Title: {title}\nDescription: {description}"

def format_ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int((seconds - int(seconds)) * 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

def split_burmese_chunks(text, max_chars=38):
    # မြန်မာစာကြောင်းရှည်တွေကို စာတန်းထိုး အကွက်ထဲ အံကိုက်ဝင်အောင် ပိုင်းပေးမည်
    raw_parts = re.split(r'(?<=[။၊\n])|\s+', text)
    chunks = []
    current = ""
    for part in raw_parts:
        if not part:
            continue
        if len(current) + len(part) <= max_chars:
            current += (" " if current and not part.startswith(("။", "၊")) else "") + part
        else:
            if current:
                chunks.append(current.strip())
            current = part
    if current:
        chunks.append(current.strip())
    return chunks if chunks else [text]

async def generate_tts_and_ass(text, audio_path, ass_path):
    communicate = edge_tts.Communicate(text, BURMESE_VOICE, rate="+8%")
    word_timings = []

    with open(audio_path, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_sec = chunk["offset"] / 10_000_000
                dur_sec = chunk["duration"] / 10_000_000
                word_timings.append((start_sec, start_sec + dur_sec, chunk["text"]))

    # ASS Subtitle ဖိုင် တည်ဆောက်ခြင်း (720x1280 9:16 အတွက် အဝါရောင်စာသား + Blur အကွက်ပေါ် အံကိုက်)
    # PrimaryColour: &H0000FFFF (BGR format -> အဝါရောင်တောက်တောက်)
    # MarginV=245 -> အောက်ခြေက Blur ဖုံးထားတဲ့ Y=930..1080 အကွက်အလယ်တည့်တည့်မှာ ကျစေရန်
    ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 1

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans Myanmar,34,&H0000FFFF,&H0000FFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,45,45,245,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    chunks = split_burmese_chunks(text, max_chars=36)

    if word_timings:
        total_audio_end = word_timings[-1][1] + 0.3
    else:
        total_audio_end = max(5.0, len(text) * 0.12)

    total_chars = sum(len(c) for c in chunks) or 1
    curr_time = 0.0
    for c in chunks:
        dur = (len(c) / total_chars) * total_audio_end
        start_str = format_ass_time(curr_time)
        end_str = format_ass_time(curr_time + dur)
        clean_c = c.replace("\n", " ")
        events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{clean_c}")
        curr_time += dur

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header + "\n".join(events))

def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return float(result.stdout.strip())

def render_final_video(video_path, audio_path, ass_path, final_path):
    audio_dur = get_duration(audio_path)

    # 1. Screen Size 9:16 (720x1280) အဖြစ် ပြောင်းမည် (ဘေးသားမဲမပေါ်အောင် Crop/Fill လုပ်မည်)
    # 2. Original စာတန်းရှိတဲ့ အောက်ခြေအကွက် (x=40, y=930, w=640, h=150) ကို Gaussian Blur နဲ့ ဖုံးမည်
    # 3. Blur အကွက်ပေါ်မှာ မြန်မာစာတန်းထိုး အဝါရောင် (.ass) ကပ်မည်
    # 4. Watermark Photo ပို့ထားရင် ညာဘက်အပေါ်ထောင့်မှာ ထပ်ကပ်မည်

    has_watermark = os.path.exists(WATERMARK_PATH)

    if has_watermark:
        filter_complex = (
            "[0:v]scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1[base];"
            "[base]crop=640:150:40:930,gblur=sigma=22[blurred];"
            "[base][blurred]overlay=40:930[bg_blur];"
            f"[bg_blur]ass={ass_path}[subbed];"
            "[1:v]scale=130:-1[wm];"
            "[subbed][wm]overlay=W-w-25:40[outv]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", video_path,
            "-i", WATERMARK_PATH,
            "-i", audio_path,
            "-filter_complex", filter_complex,
            "-map", "[outv]",
            "-map", "2:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k",
            "-t", str(audio_dur),
            final_path
        ]
    else:
        filter_complex = (
            "[0:v]scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1[base];"
            "[base]crop=640:150:40:930,gblur=sigma=22[blurred];"
            "[base][blurred]overlay=40:930[bg_blur];"
            f"[bg_blur]ass={ass_path}[outv]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-stream_loop", "-1", "-i", video_path,
            "-i", audio_path,
            "-filter_complex", filter_complex,
            "-map", "[outv]",
            "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k",
            "-t", str(audio_dur),
            final_path
        ]

    subprocess.run(cmd, check=True)

def process_recap_pipeline(chat_id, status_msg_id, raw_video, context_text):
    job_id = str(uuid.uuid4())[:8]
    tts_audio = f"/tmp/voice_{job_id}.mp3"
    ass_file = f"/tmp/sub_{job_id}.ass"
    final_video = f"/tmp/final_{job_id}.mp4"
    uploaded_video = None

    try:
        video_dur = get_duration(raw_video)
        target_words = max(120, min(350, int(video_dur * 3.8)))

        bot.edit_message_text("👀 ၂/၄ - Gemini AI က ဗီဒီယိုထဲက ဇာတ်ကွက်တွေကို ကြည့်ပြီး Script ရေးနေပါတယ်...", chat_id, status_msg_id)

        uploaded_video = client.files.upload(file=raw_video)
        while uploaded_video.state.name == "PROCESSING":
            time.sleep(2)
            uploaded_video = client.files.get(name=uploaded_video.name)

        prompt = f"""
        မင်းဟာ TikTok နဲ့ YouTube Shorts အတွက် နာမည်ကြီး Movie/Drama Recap Narrator (ဇာတ်လမ်းပြောပြသူ) တစ်ယောက် ဖြစ်တယ်။
        အခု ပူးတွဲပေးထားတဲ့ ဗီဒီယိုဖိုင်ကို အစအဆုံး သေချာကြည့်ပြီး အထဲမှာ ပါတဲ့ စာတန်းထိုး (Subtitles) တွေနဲ့ ဇာတ်ကွက်တွေအတိုင်း မြန်မာစကားပြောဟန် (Storytelling) နဲ့ တိုက်ရိုက် ပြန်ပြောပြပေးပါ။

        အပိုအချက်အလက် (ရှိခဲ့လျှင်): {context_text}

        လုံးဝ လိုက်နာရမည့် စည်းကမ်းချက်များ:
        1. ဗီဒီယိုထဲမှာ တကယ်မြင်ရတဲ့ အဖြစ်အပျက်၊ ဇာတ်ကောင်တွေရဲ့ လုပ်ရပ်နဲ့ စကားပြောတွေကိုပဲ တိုက်ရိုက် ပြောပြပါ။
        2. "တရုတ်ကားချစ်သူတွေအတွက်"၊ "သရုပ်ဆောင်ချက် ပီပြင်လွန်းလို့"၊ "အမိုက်စား ဇာတ်လမ်းလေးနဲ့ မိတ်ဆက်ပေးချင်ပါတယ်" ဆိုတဲ့ ယေဘုယျ ကြော်ငြာစာသားတွေ လုံးဝ (လုံးဝ) မထည့်ပါနဲ့။
        3. ပထမဆုံး စာကြောင်းမှာတင် ကြည့်ရှုသူ စိတ်ဝင်စားသွားမယ့် ဇာတ်ကွက် Hook နဲ့ တန်းစပါ။
        4. ဗီဒီယိုအရှည် ({int(video_dur)} စက္ကန့်) နဲ့ ကိုက်ညီအောင် မြန်မာစာလုံးရေ {target_words} လုံးခန့် ရေးပါ။
        5. ခေါင်းစဉ်တွေ၊ Bullet point တွေ၊ Emoji တွေ၊ [Hook] ဆိုတဲ့ ကွင်းစကွင်းပိတ်တွေ မထည့်ပါနဲ့။ အသံထွက်ဖတ်မယ့် စကားပြောစာသားသက်သက်ပဲ ရေးပါ။
        """

        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=[uploaded_video, prompt],
        )
        script_text = response.text.strip()

        bot.edit_message_text("🎙️ ၃/၄ - မြန်မာ AI အသံနဲ့ စာတန်းထိုး ဖန်တီးနေပါတယ်...", chat_id, status_msg_id)
        asyncio.run(generate_tts_and_ass(script_text, tts_audio, ass_file))

        bot.edit_message_text("🎬 ၄/၄ - 9:16 ဗီဒီယို + Blur + စာတန်းထိုး + Watermark တွဲဆက်နေပါတယ်...", chat_id, status_msg_id)
        render_final_video(raw_video, tts_audio, ass_file, final_video)

        bot.edit_message_text("📤 ဗီဒီယို အပြီးသတ်ပါပြီ! Telegram ထဲ ပို့ပေးနေပါတယ်...", chat_id, status_msg_id)
        with open(final_video, 'rb') as video_file:
            bot.send_video(
                chat_id,
                video_file,
                caption=f"✅ ရေခဲ Recaps (9:16 Ready)\n\n📝 Script:\n{script_text[:800]}"
            )
        bot.delete_message(chat_id, status_msg_id)

    except Exception as e:
        bot.edit_message_text(f"❌ Error တက်သွားပါတယ်: {str(e)}", chat_id, status_msg_id)

    finally:
        if uploaded_video:
            try:
                client.files.delete(name=uploaded_video.name)
            except Exception:
                pass
        for f in [raw_video, tts_audio, ass_file, final_video]:
            if os.path.exists(f):
                os.remove(f)

@bot.message_handler(commands=['start'])
def send_welcome(message):
    wm_status = "✅ Watermark ပုံ ထည့်ထားပြီး" if os.path.exists(WATERMARK_PATH) else "⚠️ Watermark ပုံ မထည့်ရသေး (Logo ပုံကို Photo အနေနဲ့ တစ်ခါပို့ထားပါ)"
    bot.reply_to(
        message,
        f"မင်္ဂလာပါ! Auto Recap Bot (9:16 + Blur + Yellow Sub)\n"
        f"Watermark Status: {wm_status}\n\n"
        "📌 အသုံးပြုနည်း:\n"
        "• Logo ပုံကို Photo အနေနဲ့ အရင်ပို့ထားပါ (Watermark အဖြစ် သိမ်းထားပေးမည်)။\n"
        "• ပြီးရင် Bilibili/TikTok Link (သို့) ဗီဒီယိုဖိုင် (MP4) ပို့လိုက်ပါ။"
    )

@bot.message_handler(content_types=['photo'])
def handle_watermark_photo(message):
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        with open(WATERMARK_PATH, 'wb') as f:
            f.write(downloaded_file)
        bot.reply_to(message, "✅ Watermark Photo ကို အောင်မြင်စွာ သိမ်းဆည်းလိုက်ပါပြီ! နောက်ထွက်မယ့် ဗီဒီယိုတိုင်းရဲ့ ညာဘက်အပေါ်ထောင့်မှာ အလိုအလျောက် ကပ်ပေးပါမယ်။")
    except Exception as e:
        bot.reply_to(message, f"❌ Watermark သိမ်းရာတွင် Error တက်ပါတယ်: {str(e)}")

@bot.message_handler(content_types=['video'])
def handle_uploaded_video(message):
    status_msg = bot.reply_to(message, "⏳ ၁/၄ - ပို့လိုက်တဲ့ ဗီဒီယိုဖိုင်ကို လက်ခံရယူနေပါတယ်...")
    job_id = str(uuid.uuid4())[:8]
    raw_video = f"/tmp/raw_{job_id}.mp4"
    caption_text = message.caption if message.caption else ""

    try:
        file_info = bot.get_file(message.video.file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        with open(raw_video, 'wb') as new_file:
            new_file.write(downloaded_file)

        process_recap_pipeline(message.chat.id, status_msg.message_id, raw_video, caption_text)
    except Exception as e:
        bot.edit_message_text(f"❌ ဗီဒီယို ဖိုင်ယူရာတွင် Error တက်ပါတယ်: {str(e)}", message.chat.id, status_msg.message_id)

@bot.message_handler(func=lambda message: True)
def handle_link(message):
    raw_text = message.text.strip()
    url_match = re.search(r'https?://[^\s]+', raw_text)

    if not url_match:
        bot.reply_to(message, "ကျေးဇူးပြုပြီး Video Link (သို့) ဗီဒီယိုဖိုင် (MP4) ပို့ပေးပါ။")
        return

    clean_url = url_match.group(0)
    job_id = str(uuid.uuid4())[:8]
    raw_video = f"/tmp/raw_{job_id}.mp4"

    status_msg = bot.reply_to(message, "⏳ ၁/၄ - ဗီဒီယို ဒေါင်းလုဒ်ဆွဲနေပါတယ်...")

    try:
        video_meta = download_video_and_info(clean_url, raw_video)
        context_text = f"User Text: {raw_text}\n{video_meta}"
        process_recap_pipeline(message.chat.id, status_msg.message_id, raw_video, context_text)
    except Exception as e:
        if os.path.exists(raw_video):
            os.remove(raw_video)
        bot.edit_message_text(f"❌ Link ဒေါင်းမရပါ (ဗီဒီယိုဖိုင် တိုက်ရိုက်ပို့ကြည့်ပါ): {str(e)}", message.chat.id, status_msg.message_id)

def run_bot():
    bot.infinity_polling()

if __name__ == "__main__":
    threading.Thread(target=run_bot).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
