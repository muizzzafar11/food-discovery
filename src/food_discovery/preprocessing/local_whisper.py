"""Run an operator-installed whisper.cpp binary once per local media batch."""
from datetime import UTC, datetime
import json
from math import isfinite
import os
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory

MEDIA = {".wav", ".mp3", ".mp4", ".m4a", ".mov", ".webm", ".flac", ".ogg"}


def settings():
    from dotenv import load_dotenv
    load_dotenv(Path(".env"))
    model = Path(os.getenv("WHISPER_MODEL") or "models/ggml-base.bin").expanduser()
    return dict(enabled=os.getenv("WHISPER_ENABLED", "").lower() == "true", model=str(model),
                model_available=model.is_file(), whisper_cli=bool(which("whisper-cli")), ffmpeg=bool(which("ffmpeg")))


def local_media(directory, source_id, explicit):
    if explicit:
        return explicit if explicit.suffix.lower() in MEDIA and explicit.is_file() else None
    if Path(source_id).name != source_id or not directory.is_dir():
        return None
    paths = [p for p in directory.iterdir() if p.stem == source_id and p.suffix.lower() in MEDIA and p.is_file()]
    return paths[0] if len(paths) == 1 else None


def parse_output(path):
    raw = json.loads(path.read_text())
    segments = []
    for row in raw["transcription"]:
        text = row["text"].strip()
        if not text or text in ("[BLANK_AUDIO]", "[ Silence ]"):
            continue
        start, end = (row["offsets"][k] / 1000 for k in ("from","to"))
        if not isfinite(start) or not isfinite(end) or not 0 <= start < end:
            raise ValueError("invalid_timestamps")
        segments.append(dict(text=text,start_seconds=start,end_seconds=end))
    if not segments:
        raise ValueError("empty_speech")
    return dict(method="whisper", language=raw["result"].get("language"), segments=segments,
                transcript=" ".join(s["text"] for s in segments))


def transcribe_files(files, config):
    if not files:
        return
    for setting in ("enabled", "model_available", "whisper_cli", "ffmpeg"):
        if not config[setting]:
            for key in files:
                yield key, None, "whisper_missing_" + setting
            return
    with TemporaryDirectory() as temp:
        waves = {}
        for index, (key, media) in enumerate(files.items()):
            wave = Path(temp) / f"{index}.wav"
            result = subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-protocol_whitelist","file,pipe",
                                     "-i",str(media.resolve()),"-map","0:a:0","-ar","16000","-ac","1",
                                     "-c:a","pcm_s16le",str(wave)], capture_output=True)
            if result.returncode:
                yield key, None, "invalid_media_or_missing_audio_stream"
            else:
                waves[key] = wave
        if waves:
            process = subprocess.run(["whisper-cli","-m",config["model"],"-l","auto","-oj","-f",*map(str,waves.values())],
                           capture_output=True)
        for key, wave in waves.items():
            try:
                row = parse_output(Path(str(wave)+".json"))
            except FileNotFoundError:
                reason = "whisper_engine_failure" if process.returncode else "missing_whisper_output"
                yield key, None, reason
                continue
            except (OSError, KeyError, TypeError, ValueError) as exc:
                yield key, None, str(exc) if str(exc) in {"empty_speech","invalid_timestamps"} else "invalid_whisper_output"
                continue
            from hashlib import sha256
            yield key, dict(row, transcript_hash=sha256(row["transcript"].encode()).hexdigest(), model=Path(config["model"]).name, source_id=key,
                            retrieved_at=datetime.now(UTC).isoformat()), None
