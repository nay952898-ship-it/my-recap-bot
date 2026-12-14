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

# မြန်မာ AI အသံ (မိန်းကလေး: my-MM-NilarNeural | ယောက်ျားလေး: my-MM-ThihaNeural)
BURMESE_VOICE = "my-MM-NilarNeural"
WATERMARK_PATH = "/tmp/watermark.png"

@app.route('/')
def home():
    return "Auto Video Recap Bot (Douyin/TikTok Multi-API + AI Auto-Blur + 9:16 + Watermark) is running!"

def resolve_short_url(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1"
    }
    try:
        r = requests.get(url, headers=headers, allow_redirects=True, timeout=15)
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
        raise Exception("Downloaded file is too small or invalid")

def download_tiktok_douyin(url, output_path):
    resolved_url = resolve_short_url(url)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*"
    }

    # Method 1: TikWM API (Resolved URL & Original URL)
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
                        return f"Title: {vid_data.get('title', '')}"
        except Exception:
            pass

    # Method 2: Douyin / TikTok Backup API (tiklydown)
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
                return f"Title: {bdata.get('title', '')}"
    except Exception:
        pass

    # Method 3: Douyin Direct Mobile Page Scrape (iesdouyin)
    video_id_match = re.search(r'(?:video/|note/|modal_id=)(\d{15,21})', resolved_url)
    if video_id_match and "douyin" in resolved_url.lower():
        vid_id = video_id_match.group(1)
        mobile_headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1"
        }
        share_page = requests.get(f"https://www.iesdouyin.com/share/video/{vid_id}/", headers=mobile_headers, timeout=20).text
        play_match = re.search(r'"play_addr":\{"uri":"([^"]+)"', share_page)
        if play_match:
            uri = play_match.group(1)
            direct_mp4 = f"https://aweme.snssdk.com/aweme/v1/play/?video_id={uri}&ratio=720p&line=0"
            download_file_from_url(direct_mp4, output_path, mobile_headers)
            return f"Title: Douyin Video {vid_id}"

    raise Exception("Douyin/TikTok API များမှ ဒေါင်းမရပါ (ဗီဒီယိုဖိုင် MP4 ကို Chat ထဲ တိုက်ရိုက်ပို့ပေးပါ)")

def download_video_and_info(url, output_path):
    is_tiktok_or_douyin = any(domain in url.lower() for domain in ["tiktok.com", "douyin.com", "iesdouyin.com"])

    if is_tiktok_or_douyin:
        return download_tiktok_douyin(url, output_path)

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

def split_burmese_chunks(text, max_chars=34):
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

    ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 1

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans Myanmar,34,&H0000FFFF,&H0000FFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,5,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    chunks = split_burmese_chunks(text, max_chars=34)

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
        events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{{\\pos(360,{sub_center_y})}}{clean_c}")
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

def prepare_9_16_base(raw_video, base_916_path):
    cmd = [
        "ffmpeg
    
