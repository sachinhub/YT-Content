import os
import sys
import json
import subprocess
import shutil
import glob

# Main orchestrator script to run the whole pipeline for a markdown script
def load_prefs():
    with open("preferences.json", "r") as f:
        return json.load(f)

def generate_audio(script_text, out_file, voice_model):
    print(f"Generating TTS Audio using {voice_model}...")
    import asyncio
    import edge_tts
    
    # Strip basic markdown for TTS
    clean_text = script_text.replace("**", "").replace("#", "").replace("[", "").replace("]", "")
    
    async def run_tts():
        communicate = edge_tts.Communicate(clean_text, voice_model)
        await communicate.save(out_file)
        
    asyncio.run(run_tts())
    print("Audio generated successfully.")

def download_background(query, fmt, out_file):
    print(f"Downloading background video for query: '{query}'...")
    cmd = [
        "yt-dlp",
        f"ytsearch1:{query}",
        "--match-filter", "duration < 120",
        "-f", fmt,
        "-o", out_file
    ]
    subprocess.run(cmd, check=True)
    print("Background downloaded.")

def render_interactive_video(audio_file, bg_file, out_video, prefs):
    print("Transcribing and rendering interactive subtitles with PIL + FFmpeg...")
    import whisper
    from PIL import Image, ImageDraw, ImageFont

    frames_dir = "temp_frames"
    os.makedirs(frames_dir, exist_ok=True)

    print("Transcribing word-level timestamps...")
    model = whisper.load_model("base")
    result = model.transcribe(audio_file, word_timestamps=True)

    words_data = []
    for segment in result.get("segments", []):
        for word_info in segment.get("words", []):
            words_data.append(word_info)

    chunks = []
    current_chunk = []
    max_words = prefs["captions"]["words_per_chunk"]
    
    for w in words_data:
        current_chunk.append(w)
        text_strip = w["word"].strip()
        if len(current_chunk) >= max_words or text_strip.endswith((".", "?", "!", ",")):
            chunks.append({
                "words": current_chunk,
                "start": current_chunk[0]["start"],
                "end": current_chunk[-1]["end"]
            })
            current_chunk = []
    if current_chunk:
        chunks.append({
            "words": current_chunk,
            "start": current_chunk[0]["start"],
            "end": current_chunk[-1]["end"]
        })

    fps = prefs["video"]["fps"]
    duration = result["segments"][-1]["end"] + 1

    font_path = prefs["captions"]["font_path"]
    if not os.path.exists(font_path):
        font_path = prefs["captions"]["backup_font_path"]
    try:
        font = ImageFont.truetype(font_path, prefs["captions"]["font_size"])
    except:
        font = ImageFont.load_default()

    print(f"Generating frames at {fps} fps...")

    def get_current_chunk(t):
        for c in chunks:
            if c["start"] - 0.1 <= t <= c["end"] + 0.1:
                active_idx = -1
                for i, w in enumerate(c["words"]):
                    if w["start"] - 0.05 <= t <= w["end"] + 0.05:
                        active_idx = i
                        break
                if active_idx == -1:
                    for i, w in enumerate(c["words"]):
                        if t >= w["start"]:
                            active_idx = i
                return c, active_idx
        return None, -1

    txt_case = prefs["captions"]["text_case"]
    y_pos = prefs["captions"]["align_y"]
    w_width = prefs["video"]["width"]
    w_height = prefs["video"]["height"]
    hlt_color = tuple(prefs["captions"]["highlight_color"])
    base_color = tuple(prefs["captions"]["base_color"])
    out_color = tuple(prefs["captions"]["outline_color"])
    inact_out_color = tuple(prefs["captions"]["inactive_outline_color"])

    for frame_idx in range(int(duration * fps)):
        t = frame_idx / fps
        chunk, active_idx = get_current_chunk(t)
        
        img = Image.new('RGBA', (w_width, w_height), (0, 0, 0, 0))
        if chunk:
            d = ImageDraw.Draw(img)
            
            words_text = [w["word"].strip() for w in chunk["words"]]
            if txt_case == "lowercase":
                words_text = [w.lower() for w in words_text]
            elif txt_case == "uppercase":
                words_text = [w.upper() for w in words_text]
                
            total_w = 0
            word_widths = []
            for word in words_text:
                bbox = d.textbbox((0, 0), word + " ", font=font)
                w_w = bbox[2] - bbox[0]
                word_widths.append(w_w)
                total_w += w_w
                
            start_x = (w_width - total_w) // 2
            
            curr_x = start_x
            for i, word in enumerate(words_text):
                if i == active_idx:
                    fill_c = hlt_color
                    out_c = out_color
                else:
                    fill_c = base_color
                    out_c = inact_out_color
                    
                for offset in [(-4, -4), (4, -4), (-4, 4), (4, 4), (-6, 0), (6, 0), (0, -6), (0, 6)]:
                    d.text((curr_x + offset[0], y_pos + offset[1]), word + " ", font=font, fill=out_c)
                    
                d.text((curr_x, y_pos), word + " ", font=font, fill=fill_c)
                curr_x += word_widths[i]
                
        img.save(os.path.join(frames_dir, f"frame_{frame_idx:05d}.png"))

    print("Compositing Final Video using FFmpeg...")
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", bg_file,
        "-framerate", str(fps), "-i", f"{frames_dir}/frame_%05d.png",
        "-i", audio_file,
        "-filter_complex", f"[0:v]scale={w_width}:{w_height}:force_original_aspect_ratio=increase,crop={w_width}:{w_height}[bg];[bg][1:v]overlay=0:0[outv]",
        "-map", "[outv]", "-map", "2:a",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", out_video
    ]
    subprocess.run(cmd, check=True)
    shutil.rmtree(frames_dir)
    print("Video generation successfully completed.")

def upload_to_youtube(video_file, title, description, prefs):
    print("Uploading to YouTube API...")
    import googleapiclient.discovery
    from googleapiclient.http import MediaFileUpload
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    client_secret_file = os.path.abspath(prefs["paths"]["credentials"])
    token_file = os.path.abspath(prefs["paths"]["token"])
    
    # Ensure client secret exists or convert it
    if not os.path.exists(client_secret_file):
        print(f"ERROR: Cannot find {client_secret_file}")
        return
        
    try:
        with open(client_secret_file, 'r') as f:
            data = json.load(f)
        if "installed" not in data and "web" not in data:
           new_data = {
               "installed": {
                   "client_id": data["client_id"],
                   "client_secret": data["client_secret"],
                   "redirect_uris": ["http://localhost"],
                   "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                   "token_uri": "https://oauth2.googleapis.com/token"
               }
           }
           with open(client_secret_file, 'w') as f:
               json.dump(new_data, f, indent=4)
    except Exception:
        pass

    creds = None
    SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(client_secret_file, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_file, "w") as token:
            token.write(creds.to_json())

    youtube = googleapiclient.discovery.build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": prefs["upload"]["default_tags"].split(","),
            "categoryId": prefs["upload"]["categoryId"]
        },
        "status": {
            "privacyStatus": prefs["upload"]["privacyStatus"],
            "selfDeclaredMadeForKids": False,
        }
    }

    insert_request = youtube.videos().insert(
        part=",".join(body.keys()),
        body=body,
        media_body=MediaFileUpload(video_file, chunksize=-1, resumable=True)
    )

    response = None
    while response is None:
        status, response = insert_request.next_chunk()
        if status:
            print(f"Uploaded {int(status.progress() * 100)}%")

    print(f"Upload Complete! Watch URL: https://youtu.be/{response['id']}")

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python generate_short.py 'Title' 'Description text' '/path/to/script.md'")
        sys.exit(1)

    title = sys.argv[1]
    desc = sys.argv[2]
    script_path = sys.argv[3]
    
    with open(script_path, 'r') as f:
        script_text = f.read()

    prefs = load_prefs()
    
    # Run the pipeline
    audio_file = "speech.mp3"
    bg_file = "bg.mp4"
    final_video = "final_short.mp4"
    
    generate_audio(script_text, audio_file, prefs["voice"]["model"])
    download_background(prefs["video"]["background_search_query"], prefs["video"]["yt_dlp_format"], bg_file)
    render_interactive_video(audio_file, bg_file, final_video, prefs)
    def format_title(base_title, prefs):
        suffix = prefs["upload"]["title_suffix"]
        # YouTube title limit is 100 chars, so trim if necessary
        max_base_len = 100 - len(suffix)
        if len(base_title) > max_base_len:
            base_title = base_title[:max_base_len-3] + "..."
        if not base_title.endswith(suffix):
             return f"{base_title}{suffix}"
        return base_title

    def format_description(base_desc, prefs):
        tags = prefs["upload"]["default_tags"].split(",")
        formatted_tags = " ".join([f"#{tag.strip().replace(' ', '')}" for tag in tags])
        template = prefs["upload"]["description_template"]
        return template.replace("{description}", base_desc).replace("{tags}", formatted_tags)
        
    final_title = format_title(title, prefs)
    final_desc = format_description(desc, prefs)
    
    upload_to_youtube(final_video, final_title, final_desc, prefs)
    
    # Cleanup temporary files
    print("Cleaning up temporary files...")
    for f in [audio_file, bg_file, final_video]:
        if os.path.exists(f):
            os.remove(f)
    for part_file in glob.glob("*.part*"):
        try:
            os.remove(part_file)
        except OSError:
            pass
    for m4a_file in glob.glob("*.m4a"):
        try:
            os.remove(m4a_file)
        except OSError:
            pass
    print("Pipeline finished successfully.")
