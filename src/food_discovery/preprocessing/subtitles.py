"""Parse native subtitle cues without interpreting captions or model output."""

import html
import json
import re


class SubtitleError(ValueError):
    """A stable, safe failure code for one subtitle track."""


VTT_HEADER = re.compile(r"^WEBVTT(?:[ \t][^\n]*)?(?:\n|$)")
TIMESTAMP = r"(?:[0-9]{2,8}:)?[0-5][0-9]:[0-5][0-9][.,][0-9]{3}"
CUE_TIMING = re.compile(rf"^({TIMESTAMP})[ \t]+-->[ \t]+({TIMESTAMP})(?:[ \t]+[^\n]*)?$")
CUE_TAG = re.compile(
    rf"</?(?:[biucvr]|lang|ruby|rt|font)(?=[\s.>])[^>]*>|<{TIMESTAMP}>", re.I
)
RUBY_ANNOTATION = re.compile(r"<rt(?:\s[^>]*)?>.*?</rt>", re.I | re.S)


def subtitle_format(text):
    """Identify a plausible subtitle container from content, not URL or MIME hints."""
    probe = text.lstrip("\ufeff \t\r\n").replace("\r\n", "\n").replace("\r", "\n")
    if VTT_HEADER.match(probe):
        return "webvtt"
    if probe.startswith("{"):
        return "tiktok_json"
    lines = probe.split("\n", 2)
    if lines and (CUE_TIMING.fullmatch(lines[0]) or (
        len(lines) > 1 and re.fullmatch(r"[0-9]+", lines[0]) and CUE_TIMING.fullmatch(lines[1])
    )):
        return "srt"
    return None


def seconds(value):
    parts = value.replace(",", ".").split(":")
    return sum(float(part) * 60 ** i for i, part in enumerate(reversed(parts)))


def cue_lines(text):
    text = RUBY_ANNOTATION.sub("", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = html.unescape(CUE_TAG.sub("", text))
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", text):
        raise SubtitleError("invalid_response")
    return [line for raw in text.splitlines() if (line := " ".join(raw.split()))]


def timed_cues(text, kind):
    blocks = re.split(r"\n(?:[ \t]*\n)+", text.strip())
    if kind == "webvtt":
        header = blocks.pop(0)
        if "-->" in header:
            raise SubtitleError("invalid_response")
    for block in blocks:
        lines = block.splitlines()
        if kind == "webvtt" and (re.fullmatch(r"NOTE(?:[ \t].*)?", lines[0]) or lines[0] in ("STYLE", "REGION")):
            continue
        timing_line = 0 if "-->" in lines[0] else 1
        if (timing_line == 1 and (len(lines) < 2 or kind == "srt" and not re.fullmatch(r"[0-9]+", lines[0]))
                or not (timing := CUE_TIMING.fullmatch(lines[timing_line].strip()))):
            raise SubtitleError("invalid_response")
        start, end = timing.groups()
        payload = lines[timing_line + 1:]
        if any(CUE_TIMING.fullmatch(line.strip()) for line in payload):
            raise SubtitleError("invalid_response")
        yield seconds(start), seconds(end), "\n".join(payload)


def tiktok_json_cues(text):
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        raise SubtitleError("invalid_response") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("utterances"), list) or payload.get("error"):
        raise SubtitleError("invalid_response")
    for entry in payload["utterances"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
            raise SubtitleError("invalid_response")
        start, end = entry.get("start_time"), entry.get("end_time")
        if any(type(value) not in (int, float) or not 0 <= value <= 10**10 for value in (start, end)):
            raise SubtitleError("invalid_response")
        yield start / 1000, end / 1000, entry["text"]


def spoken_text(cues):
    """Remove repeated display lines in overlapping rolling cues, retaining the source segments."""
    parts = []
    prior = None
    for start, end, lines in cues:
        if prior is None:
            parts.extend(lines)
        else:
            prev_start, prev_end, previous = prior
            if start == prev_start and lines == previous:
                pass  # Same timed display repeated, with no new words.
            elif prev_start <= start < prev_end:
                # A repeated full line followed by new lines is evidence of a rolling display.
                overlap = next((i for i in range(min(2, len(previous), len(lines) - 1), 0, -1)
                                if previous[-i:] == lines[:i]), 0)
                parts.extend(lines[overlap:])
            else:
                parts.extend(lines)
        prior = start, end, lines
    return " ".join(parts)


def parse_subtitles(text):
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise SubtitleError("empty_transcript")
    if text.startswith("<"):
        raise SubtitleError("invalid_response")
    kind = subtitle_format(text)
    if kind is None:
        raise SubtitleError("unsupported_format")
    records = tiktok_json_cues(text) if kind == "tiktok_json" else timed_cues(text, kind)
    cues = []
    for start, end, raw in records:
        if end <= start:
            raise SubtitleError("invalid_response")
        if lines := cue_lines(raw):
            cues.append((start, end, lines))
    if not cues:
        raise SubtitleError("empty_transcript")
    segments = [dict(start_seconds=start, end_seconds=end, text=" ".join(lines))
                for start, end, lines in cues]
    return dict(subtitle_format=kind, transcript=spoken_text(cues), segments=segments)
