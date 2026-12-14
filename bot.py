import os
import re
import json
import time
import uuid
import asyncio
import subprocess
import threading
import requests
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

BURMESE_VOICE = "my-MM-NilarNeural"
WATERMARK_PATH = "/tmp/watermark.png"

@app.route('/')
def home():
    return "Auto Video Recap Bot is running!"

def resolve_short_url(url):
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15"
    try:
        r = requests.get(url, headers={"User-Agent": ua}, allow_redirects=True, timeout=15)
        return r.url.split("?")[0] if "?" in r.url else r.url
    except Exception:
        return url

def download_file_from_url(video_url, output_path, headers):
    if video_url.startswith("/"):
        video_url = "https://www.tikwm.com" + video_url
    vid_resp = requests.get(video_url, headers=headers, stream=True, timeout=60)
    vid_resp.raise_for_status()
    with open(output_path, "wb") as f:
        for chunk in vid_resp.iter_content(chunk_size=8192):
            if chunk:
                f.write(chunk)
    if os.path.getsize(output_path) < 10000:
        raise Exception("Downloaded file is too small")

def download_tiktok_douyin(url, output_path):
    resolved_url = resolve_short_url(url)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*"
    }

    for target_url in [resolved_url, url]:
        try:
            resp = requests.post(
                "https://www.tikwm.com/api/",
                data={"url": target_url, "hd": 1},
                headers=headers,
                timeout=25
            )
            if resp.text and resp.text.strip().startswith("{"):
                data = resp.json()
                if data.get("code") == 0 and data.get("data"):
                    vid_data = data["data"]
                    video_url = vid_data.get("hdplay") or vid_data.get("play")
                    if video_url:
                        download_file_from_url(video_url, output_path, headers)
                        return "Title: " + str(vid_data.get("title", ""))
        except Exception:
            pass

    try:
        backup_resp = requests.get(
            "https://api.tiklydown.eu.org/api/download",
            params={"url": resolved_url},
            headers=headers,
            timeout=25
        )
        if backup_resp.text and backup_resp.text.strip().startswith("{"):
            bdata = backup_resp.json()
            v_info = bdata.get("video", {})
            video_url = v_info.get("noWatermark") or v_info.get("watermark")
            if video_url:
                download_file_from_url(video_url, output_path, headers)
                return "Title: " + str(bdata.get("title", ""))
    except Exception:
        pass

    video_id_match = re.search(r'(?:video/|note/|modal_id=)(\d{15,21})', resolved_url)
    if video_id_match and "douyin" in resolved_url.lower():
        vid_id = video_id_match.group(1)
        m_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15"
        m_headers = {"User-Agent": m_ua}
        share_url = f"https://www.iesdouyin.com/share/video/{vid_id}/"
        share_page = requests.get(share_url, headers=m_headers, timeout=20).text
        play_match = re.search(r'"play_addr":\{"uri":"([^"]+)"', share_page)
        if play_match:
            uri = play_match.group(1)
            direct_mp4 = f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=720p&line=0"
            download_file_from_url(direct_mp4, output_path, m_headers)
            return f"Title: Douyin Video {vid_id}"

    raise Exception("API များမှ ဒေါင်းမရပါ (MP4 ဖိုင် တိုက်ရိုက်ပို့ပေးပါ)")

def download_video_and_info(url, output_path):
    lower_url = url.lower()
    if any(d in lower_url for d in ["tiktok.com", "douyin.com", "iesdouyin.com"]):
        return download_tiktok_douyin(url, output_path)

    ydl_opts = {
        'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best',
        'outtmpl': output_path,
        'quiet': True,
        'no_warnings': True,
        'merge_output_format': 'mp4',
        'extractor_args': {'youtube': {'player_client': ['android', 'web']}}
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        title = info.get('title', '')
        desc = info.get('description', '')[:1000]
        return f"Title: {title}\nDescription: {desc}"

def format_ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int((seconds - int(seconds)) * 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

def split_burmese_chunks(text, max_chars=34):
    raw_parts = re.split(r'(?<=[။၊\n])|\s+', text)
    chunks = []
    current = ""
    for part in raw_parts:
        if not part:
            continue
        if len(current) + len(part) <= max_chars:
            sep = " " if current and not part.startswith(("။", "၊")) else ""
            current = current + sep + part
        else:
            if current:
                chunks.append(current.strip())
            current = part
    if current:
        chunks.append(current.strip())
    return chunks if chunks else [text]

async def generate_tts_and_ass(text, audio_path, ass_path, sub_center_y):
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

    ass_lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 720",
        "PlayResY: 1280",
        "WrapStyle: 1",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Noto Sans Myanmar,34,&H0000FFFF,&H0000FFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,5,40,40,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    ]

    chunks = split_burmese_chunks(text, max_chars=34)
    total_audio_end = (word_timings[-1][1] + 0.3) if word_timings else max(5.0, len(text) * 0.12)
    total_chars = sum(len(c) for c in chunks) or 1
    curr_time = 0.0

    for c in chunks:
        dur = (len(c) / total_chars) * total_audio_end
        s_str = format_ass_time(curr_time)
        e_str = format_ass_time(curr_time + dur)
        clean_c = c.replace("\n", " ")
        pos_tag = "{\\pos(360," + str(sub_center_y) + ")}"
        line = "Dialogue: 0," + s_str + "," + e_str + ",Default,,0,0,0,," + pos_tag + clean_c
        ass_lines.append(line)
        curr_time += dur

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write("\n".join(ass_lines))

def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return float(res.stdout.strip())

def prepare_9_16_base(raw_video, base_916_path):
    vf = "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1"
    cmd = [
        "ffmpeg", "-y", "-i", raw_video,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
        "-an", base_916_path
    ]
    subprocess.run(cmd, check=True)

def render_final_video(base_916_path, audio_path, ass_path, final_path, blur_y, blur_h):
    audio_dur = get_duration(audio_path)
    has_wm = os.path.exists(WATERMARK_PATH)

    p1 = f"[0:v]crop=700:{blur_h}:10:{blur_y},gblur=sigma=45,drawbox=x=0:y=0:w=iw:h=ih:color=black@0.38:t=fill[blurred];"
    p2 = f"[0:v][blurred]overlay=10:{blur_y}[bg_blur];"

    if has_wm:
        p3 = f"[bg_blur]ass={ass_path}[subbed];[1:v]scale=130:-1[wm];[subbed][wm]overlay=W-w-25:40[outv]"
        fc = p1 + p2 + p3
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", base_916_path,
            "-i", WATERMARK_PATH, "-i", audio_path,
            "-filter_complex", fc, "-map", "[outv]", "-map", "2:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k", "-t", str(audio_dur), final_path
        ]
    else:
        p3 = f"[bg_blur]ass={ass_path}[outv]"
        fc = p1 + p2 + p3
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", base_916_path,
            "-i", audio_path,
            "-filter_complex", fc, "-map", "[outv]", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-c:a", "aac", "-b:a", "128k", "-t", str(audio_dur), final_path
        ]

    subprocess.run(cmd, check=True)

def process_recap_pipeline(chat_id, status_msg_id, raw_video, context_text):
    job_id = str(uuid.uuid4())[:8]
    base_916 = f"/tmp/base916_{job_id}.mp4"
    tts_audio = f"/tmp/voice_{job_id}.mp3"
    ass_file = f"/tmp/sub_{job_id}.ass"
    final_video = f"/tmp/final_{job_id}.mp4"
    uploaded_video = None

    try:
        bot.edit_message_text("📐 ၂/၄ - 9:16 ပြောင်းပြီး မူရင်းစာတန်း နေရာကို AI နဲ့ တိုင်းတာနေပါတယ်...", chat_id, status_msg_id)
        prepare_9_16_base(raw_video, base_916)

        video_dur = get_duration(base_916)
        target_words = max(120, min(350, int(video_dur * 3.8)))

        uploaded_video = client.files.upload(file=base_916)
        while uploaded_video.state.name == "PROCESSING":
            time.sleep(2)
            uploaded_video = client.files.get(name=uploaded_video.name)

        prompt = (
            "မင်းဟာ TikTok နဲ့ YouTube Shorts အတွက် Movie/Drama Recap Narrator ဖြစ်သလို ဗီဒီယိုထဲက မူရင်းစာတန်း နေရာကို အတိအကျ တိုင်းတာပေးရမယ့်သူ ဖြစ်တယ်။\n"
            "ပူးတွဲပေးထားတဲ့ 9:16 ဗီဒီယိုကို အစအဆုံး ကြည့်ပြီး အောက်ပါ JSON format တစ်ခုတည်းကိုပဲ တိတိကျကျ ပြန်ပေးပါ (Markdown ```json မထည့်ပါနဲ့):\n"
            '{"sub_top_percent": 72, "sub_bottom_percent": 86, "script": "မြန်မာလို စကားပြော Recap Script အပြည့်အစုံ"}\n\n'
            "စည်းကမ်းချက်များ:\n"
            "1. sub_top_percent နဲ့ sub_bottom_percent: ဗီဒီယို မျက်နှာပြင် အပေါ်ဆုံး (0) မှ အောက်ဆုံး (100) အတွင်း မူရင်းစာတန်း ပေါ်နေတဲ့ နေရာရဲ့ အပေါ်ဆုံးရာခိုင်နှုန်း (sub_top_percent) နဲ့ အောက်ဆုံးရာခိုင်နှုန်း (sub_bottom_percent) ကို အတိအကျ ရှာပေးပါ (အပေါ် ၃%၊ အောက် ၃% ပိုချဲ့ပေးပါ)။ စာတန်းမပါရင် 74 နဲ့ 88 ထည့်ပါ။\n"
            f"2. script: ဗီဒီယိုထဲက ဇာတ်ကွက်အတိုင်း မြန်မာစကားပြောဟန်နဲ့ စာလုံးရေ {target_words} လုံးခန့် ရေးပါ။ ကြော်ငြာစာသား/ခေါင်းစဉ်/Emoji မထည့်ပါနဲ့။\n"
            f"အပိုအချက်အလက်: {context_text}"
        )

        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=[uploaded_video, prompt],
        )

        raw_res = re.sub(r'^```json\s*|\s*```$', '', response.text.strip()).strip()

        try:
            data = json.loads(raw_res)
            top_pct = max(5, min(85, int(data.get("sub_top_percent", 74))))
            bot_pct = max(top_pct + 10, min(98, int(data.get("sub_bottom_percent", 88))))
            script_text = data.get("script", "").strip()
        except Exception:
            top_pct, bot_pct = 74, 88
            script_text = raw_res

        blur_y = int((top_pct / 100.0) * 1280)
        blur_h = max(130, int(((bot_pct - top_pct) / 100.0) * 1280))
        if blur_y + blur_h > 1270:
            blur_y = 1270 - blur_h
        sub_center_y = blur_y + (blur_h // 2)

        bot.edit_message_text("🎙️ ၃/၄ - မြန်မာ AI အသံနဲ့ စာတန်းထိုး ဖန်တီးနေပါတယ်...", chat_id, status_msg_id)
        asyncio.run(generate_tts_and_ass(script_text, tts_audio, ass_file, sub_center_y))

        bot.edit_message_text("🎬 ၄/၄ - Blur + မြန်မာစာတန်းထိုး + Watermark တွဲဆက်နေပါတယ်...", chat_id, status_msg_id)
        render_final_video(base_916, tts_audio, ass_file, final_video, blur_y, blur_h)

        bot.edit_message_text("📤 ဗီဒီယို အပြီးသတ်ပါပြီ! Telegram ထဲ ပို့ပေးနေပါတယ်...", chat_id, status_msg_id)
        with open(final_video, 'rb') as video_file:
            bot.send_video(
                chat_id,
                video_file,
                caption=f"✅ ရေခဲ Recaps (Auto Blur Y: {blur_y}px)\n\n📝 Script:\n{script_text[:800]}"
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
        for f in [raw_video, base_916, tts_audio, ass_file, final_video]:
            if os.path.exists(f):
                os.remove(f)

@bot.message_handler(commands=['start'])
def send_welcome(message):
    wm_status = "✅ Watermark ပုံ ထည့်ထားပြီး" if os.path.exists(WATERMARK_PATH) else "⚠️ Watermark ပုံ မထည့်ရသေး (Logo ပုံကို Photo အနေနဲ့ တစ်ခါပို့ထားပါ)"
    bot.reply_to(
        message,
        f"မင်္ဂလာပါ! Auto Recap Bot (Douyin/TikTok Multi-API + AI Auto-Blur)\n"
        f"Watermark Status: {wm_status}\n\n"
        "📌 အသုံးပြုနည်း:\n"
        "• Logo ပုံကို Photo အနေနဲ့ အရင်ပို့ထားပါ (Watermark အဖြစ် သိမ်းထားပေးမည်)။\n"
        "• ပြီးရင် Douyin / TikTok / Bilibili Link (သို့) ဗီဒီယိုဖိုင် (MP4) ပို့လိုက်ပါ။"
    )

@bot.message_handler(content_types=['photo'])
def handle_watermark_photo(message):
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        with open(WATERMARK_PATH, 'wb') as f:
            f.write(downloaded_file)
        bot.reply_to(message, "✅ Watermark Photo ကို အောင်မြင်စွာ သိမ်းဆည်းလိုက်ပါပြီ!")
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
    bot.remove_webhook()
    time.sleep(2)
    bot.infinity_polling(skip_pending=True)

if __name__ == "__main__":
    threading.Thread(target=run_bot).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
