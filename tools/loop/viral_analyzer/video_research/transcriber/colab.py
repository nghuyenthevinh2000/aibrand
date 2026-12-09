"""Deploy Qwen3-ASR-1.7B on Google Colab and transcribe local audio/video files."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional

from tools.loop.viral_analyzer.video_research.transcriber.cloud import CloudTranscriber
from tools.loop.viral_analyzer.video_research.transcriber.transcriber import extract_audio_ffmpeg

DEFAULT_SESSION = "qwen-asr"
DEFAULT_MODEL_ID = "Qwen/Qwen3-ASR-1.7B"
DEFAULT_DRIVE_DIR = "/content/drive/MyDrive/Research/Qwen3-ASR-1.7B"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

_REMOTE_DEPLOY_SCRIPT = """
import os, re, subprocess, time, urllib.request
from pathlib import Path

MODEL_ID = {model_id!r}
MODEL_DIR = {drive_dir!r}
API_KEY = {api_key!r}

if not (Path(MODEL_DIR) / "config.json").exists():
    raise RuntimeError(f"DRIVE_NOT_READY: {{MODEL_DIR}}/config.json missing")

try:
    import qwen_asr, fastapi, uvicorn  # noqa: F401
except ImportError:
    subprocess.run(["pip", "install", "-q", "-U", "qwen-asr", "fastapi", "uvicorn", "python-multipart"], check=True)

server_code = '''import os, subprocess, tempfile, threading
from pathlib import Path
from typing import Optional
import torch, uvicorn
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from qwen_asr import Qwen3ASRModel

MODEL_ID = os.environ["ASR_MODEL_ID"]
MODEL_DIR = os.environ["ASR_MODEL_DIR"]
API_KEY = os.environ.get("ASR_API_KEY", "").strip()

dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else torch.float16
asr_model = Qwen3ASRModel.from_pretrained(MODEL_DIR, dtype=dtype, device_map="auto")
app = FastAPI(title="Qwen3-ASR Server")
_lock = threading.Lock()

@app.get("/health")
def health():
    return {{"status": "ok", "model": MODEL_ID}}

@app.post("/audio/transcriptions")
@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    model: str = Form(MODEL_ID),
    language: Optional[str] = Form(None),
    response_format: str = Form("verbose_json"),
    authorization: Optional[str] = Header(None),
):
    if API_KEY and authorization != f"Bearer {{API_KEY}}":
        raise HTTPException(status_code=401, detail="Invalid or missing Bearer token")
    suffix = Path(file.filename or "upload.mp4").suffix or ".mp4"
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / f"in{{suffix}}"
        wav = Path(tmpdir) / "audio.wav"
        src.write_bytes(await file.read())
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(src), "-vn", "-ar", "16000", "-ac", "1", str(wav)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        if proc.returncode != 0 or not wav.exists():
            raise HTTPException(status_code=400, detail=f"ffmpeg failed: {{proc.stderr[-300:]}}")
        with _lock:
            res = asr_model.transcribe(audio=str(wav), language=language or None)[0]
        text = (res.text or "").strip()
        if response_format == "json":
            return {{"text": text}}
        return {{"text": text, "language": res.language or language or "", "segments": []}}

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
'''

def _healthy():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False

if not _healthy():
    Path("/content/server.py").write_text(server_code)
    env = {{**os.environ, "ASR_MODEL_ID": MODEL_ID, "ASR_MODEL_DIR": MODEL_DIR, "ASR_API_KEY": API_KEY}}
    subprocess.Popen(
        ["python3", "/content/server.py"],
        env=env,
        stdout=open("/content/server.log", "w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(180):
        if _healthy():
            break
        time.sleep(2)
    else:
        raise RuntimeError(Path("/content/server.log").read_text()[-1500:])

tunnel_log = Path("/content/pinggy.log")
existing = tunnel_log.read_text() if tunnel_log.exists() else ""
m = re.search(r"https://[a-z0-9.-]+\\.pinggy(?:-free)?\\.(?:link|net)", existing)
pinggy_up = subprocess.run(["pgrep", "-f", "a.pinggy.io"], stdout=subprocess.DEVNULL).returncode == 0
if not (pinggy_up and m):
    subprocess.run(["pkill", "-f", "a.pinggy.io"], check=False)
    subprocess.Popen(
        ["ssh", "-p", "443", "-o", "StrictHostKeyChecking=no", "-o", "ServerAliveInterval=30", "-R", "0:127.0.0.1:8000", "a.pinggy.io"],
        stdin=subprocess.DEVNULL,
        stdout=open(tunnel_log, "w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(25):
        m = re.search(r"https://[a-z0-9.-]+\\.pinggy(?:-free)?\\.(?:link|net)", tunnel_log.read_text())
        if m:
            break
        time.sleep(1)
    else:
        raise RuntimeError(tunnel_log.read_text()[-1000:])

print("PUBLIC_URL=" + m.group(0))
"""


def _run_colab(args: list[str], input_text: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["colab", *args],
        input=input_text,
        text=True,
        capture_output=True,
    )


def deploy_colab(
    session: str = DEFAULT_SESSION,
    gpu: str = "T4",
    auth: str = "adc",
    model_id: str = DEFAULT_MODEL_ID,
    drive_dir: str = DEFAULT_DRIVE_DIR,
    api_key: str = "",
) -> str:
    """Provision/reuse a Colab GPU session, ensure Drive + server + Pinggy tunnel, and return its URL."""
    sessions = _run_colab([f"--auth={auth}", "sessions"])
    if sessions.returncode != 0:
        raise RuntimeError(f"colab sessions failed: {sessions.stderr.strip()}")
    if session not in sessions.stdout:
        created = _run_colab([f"--auth={auth}", "new", "-s", session, "--gpu", gpu])
        if created.returncode != 0:
            raise RuntimeError(f"colab new failed: {created.stderr.strip() or created.stdout.strip()}")

    script = _REMOTE_DEPLOY_SCRIPT.format(model_id=model_id, drive_dir=drive_dir, api_key=api_key)
    res = _run_colab([f"--auth={auth}", "exec", "-s", session, "--timeout", "300"], input_text=script)
    if res.returncode != 0:
        out = (res.stdout + "\n" + res.stderr).strip()
        if "DRIVE_NOT_READY" in out:
            raise RuntimeError(
                f"Google Drive not mounted/synced on '{session}'. Run: colab --auth={auth} drivemount -s {session}"
            )
        raise RuntimeError(f"Colab deploy failed:\n{out[-1500:]}")

    m = re.search(r"PUBLIC_URL=(https://\S+)", res.stdout)
    if not m:
        raise RuntimeError(f"Missing PUBLIC_URL in Colab output:\n{res.stdout}")
    return m.group(1)


def transcribe_media(
    media_path: Path,
    endpoint: str,
    api_key: str = "colab-no-auth",
    model: str = DEFAULT_MODEL_ID,
    language: Optional[str] = None,
    extract_audio: bool = True,
) -> Dict[str, Any]:
    """Transcribe a local audio or video file against the deployed Colab endpoint."""
    client = CloudTranscriber(
        api_key=api_key or "colab-no-auth",
        endpoint=endpoint,
        model=model,
        language=language,
        timeout=120.0,
    )
    if extract_audio and media_path.suffix.lower() in VIDEO_EXTS:
        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / f"{media_path.stem}.wav"
            if extract_audio_ffmpeg(media_path, wav_path, max_duration_sec=600):
                return client.transcribe_audio(wav_path)
    return client.transcribe_audio(media_path)


def stop_colab(session: str = DEFAULT_SESSION, auth: str = "adc") -> None:
    """Stop and release the Colab session."""
    res = _run_colab([f"--auth={auth}", "stop", "-s", session])
    if res.returncode != 0:
        raise RuntimeError(f"colab stop failed: {res.stderr.strip() or res.stdout.strip()}")


def transcribe_and_shutdown(
    media_path: Path,
    session: str = DEFAULT_SESSION,
    gpu: str = "T4",
    auth: str = "adc",
    drive_dir: str = DEFAULT_DRIVE_DIR,
    api_key: str = "",
    language: Optional[str] = None,
    extract_audio: bool = True,
) -> Dict[str, Any]:
    """Deploy Colab, transcribe media, and always stop the Colab VM afterward."""
    endpoint = deploy_colab(session=session, gpu=gpu, auth=auth, drive_dir=drive_dir, api_key=api_key)
    try:
        return transcribe_media(
            media_path=media_path,
            endpoint=endpoint,
            api_key=api_key or "colab-no-auth",
            language=language,
            extract_audio=extract_audio,
        )
    finally:
        stop_colab(session=session, auth=auth)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deploy Qwen3-ASR on Colab and transcribe audio/video.")
    parser.add_argument("media", nargs="?", type=Path, help="Path to local audio or video file")
    parser.add_argument("--session", default=DEFAULT_SESSION, help="Colab session name")
    parser.add_argument("--gpu", default="T4", help="Colab GPU type")
    parser.add_argument("--auth", default="adc", choices=["adc", "oauth2"], help="colab-cli auth mode")
    parser.add_argument("--drive-dir", default=DEFAULT_DRIVE_DIR, help="Model directory on Google Drive")
    parser.add_argument("--endpoint", default="", help="Skip deploy and use an existing endpoint URL")
    parser.add_argument("--api-key", default=os.environ.get("ASR_API_KEY", ""), help="Optional Bearer token")
    parser.add_argument("--language", default=None, help="Optional language hint")
    parser.add_argument("--no-extract-audio", action="store_true", help="Upload raw video without local ffmpeg extraction")
    parser.add_argument("--deploy-only", action="store_true", help="Deploy Colab server and print endpoint URL")
    parser.add_argument("--shutdown", action="store_true", help="Stop the Colab session after transcription finishes")
    parser.add_argument("--stop", action="store_true", help="Stop the Colab session")
    parser.add_argument("--out", type=Path, default=None, help="Optional path to write JSON result")
    args = parser.parse_args(argv)

    if args.stop:
        stop_colab(session=args.session, auth=args.auth)
        print(f"Stopped Colab session '{args.session}'.")
        return 0

    endpoint = args.endpoint.strip() or deploy_colab(
        session=args.session,
        gpu=args.gpu,
        auth=args.auth,
        drive_dir=args.drive_dir,
        api_key=args.api_key,
    )
    if args.deploy_only or args.media is None:
        print(json.dumps({"endpoint": endpoint, "model": DEFAULT_MODEL_ID}, indent=2))
        return 0

    if not args.media.exists():
        print(f"File not found: {args.media}", file=sys.stderr)
        return 1

    try:
        result = transcribe_media(
            media_path=args.media,
            endpoint=endpoint,
            api_key=args.api_key or "colab-no-auth",
            language=args.language,
            extract_audio=not args.no_extract_audio,
        )
    finally:
        if args.shutdown:
            stop_colab(session=args.session, auth=args.auth)
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
