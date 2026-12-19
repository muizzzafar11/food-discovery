# Native subtitle retrieval

[Back to the README](../README.md)

Phase 13H.1 reads subtitle metadata already present in the source-specific raw artifacts. It stores selected native transcripts separately from collection, processing, extraction and the database. Run it explicitly after collection when supported. Temporary signed subtitle links can expire, so retrieve them promptly. This phase does not refresh links or run collection automatically.

## What is available

| Source | Saved videos | Subtitle tracks in the current artifacts |
| --- | ---: | --- |
| TikTok | 20 | 19 English `eng-US` ASR tracks under `raw.videoMeta.subtitleLinks`; one video has no track |
| Instagram | 9 | No native subtitle metadata. The saved captions are post descriptions. |
| YouTube | 16 | No native subtitle tracks or text. All saved `contentDetails.caption` flags are false. |

TikTok track selection prefers English, then French. Within a language preference, original or human-provided tracks precede tracks with unknown origins and automatic tracks. Equal priorities preserve the order provided by the saved metadata. Other and unknown languages keep their recorded label, or `null` when absent. The application tries the first trusted link on the selected track. It never translates text. A YouTube availability flag provides no track or text and the official captions download workflow requires permission to edit the captions. A generated Instagram Actor transcript is separate from native subtitles. [YouTube captions documentation](https://developers.google.com/youtube/data/guides/implementation/captions) · [Instagram Actor input options](https://apify.com/apify/instagram-reel-scraper/input-schema)

## Preview and retrieve

```sh
uv run --locked food-discovery transcribe --source tiktok --dry-run
uv run --locked food-discovery transcribe --source instagram --dry-run
uv run --locked food-discovery transcribe --source youtube --dry-run
```

A dry run reads local files only and shows metadata availability, existing coverage, and the number of unique links planned. It does not verify whether those links still work or what they serve.

The following commands perform live subtitle-only reads from the saved links. The first selects up to three eligible pending videos. The second processes the remaining eligible pending videos.

```sh
uv run --locked food-discovery transcribe --source tiktok --limit 3
uv run --locked food-discovery transcribe --source tiktok
```

Use `--source-ids ID1 ID2` to select exact string identifiers and `--force` to refresh a previously successful transcript. Without `--force`, successful transcripts are skipped. `--limit` applies after source-ID selection and eligibility checks. Equal selected URLs share one retrieval and parse result within the same run. A failed forced refresh keeps the previous successful transcript.

## Response handling

The current TikTok URLs include `mime_type=video_mp4`. That query parameter is not evidence of the body type. The reader inspects response status, headers, and a bounded prefix of the body. It accepts UTF-8 WebVTT, SubRip (SRT), and TikTok JSON with `utterances` containing `text` and millisecond `start_time` and `end_time`. The JSON shape is independently documented in a native-caption client implementation. No extra downloader is used. [WebVTT specification](https://www.w3.org/TR/webvtt/) · [TikTok JSON caption format reference](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/tiktok.py)

Requests use HTTPS to the two exact TikTok subtitle hosts seen in the saved artifacts. Redirects are checked before following, with a maximum of three hops. Signed parameters are left intact and request logging is suppressed for subtitle requests. Requests use no account cookies, credentials, or environment proxies. Responses have a 1 MiB cap and unrecognized or binary content is rejected after a bounded probe. Compressed responses are unsupported. Timeouts and HTTP failures are reported without including signatures or response bodies. HTTP 403 alone means access was denied. The `expired` status requires an explicit provider expiration code.

The pipeline does not automatically retry a failed link or switch to a second format or provider. A rate limit defers the remainder of the run. Later manual runs can retry pending videos, but a temporary link may still be unavailable. No media file is downloaded or saved.

## Files and failure statuses

Successes are stored atomically in `data/transcripts/<source>.json`. Each source ID has one successful record, even if a newer attempt fails. The envelope contains `source`, `updated_at`, and `videos`. A record has this shape:

```json
{
  "source_id": "000123456789",
  "method": "native_subtitles",
  "language": "eng-US",
  "subtitle_source": "ASR",
  "subtitle_source_label": "automatic speech recognition",
  "subtitle_version": "1:big_caption",
  "subtitle_format": "webvtt",
  "transcript": "The shawarma costs $12.",
  "segments": [
    {"start_seconds": 0.0, "end_seconds": 3.2, "text": "The shawarma costs $12."}
  ],
  "retrieved_at": "2026-12-15T12:00:00+00:00"
}
```

The transcript removes formatting and conservatively removes repeated display lines in overlapping rolling captions. Timestamped segments retain the cleaned source cue text. Repeated speech in independent cues stays intact. Generated files exclude raw subtitle payloads, signed track URLs and request data.

The separate file `data/failed/transcription/<source>.json` keeps the latest diagnostic per attempted source ID, including `reason`, `status`, `attempted_at`, and whether an older success was retained. A later success removes the diagnostic. The command prints counts for metadata, payload retrieval, parsing and video-level storage separately.

- Exit `0` means the command completed without operating failures. Expected cases include no native metadata, unusable tracks and unsafe stored links rejected before dispatch.
- Exit `1` means at least one selected subtitle had an operational failure, such as access denial, expiry, rate limiting, timeout, an unsafe redirect or invalid content. Independent successful transcripts are retained.
- Exit `2` means invalid arguments or a local artifact read, validation or storage error.

```sh
uv run --locked python -m json.tool data/transcripts/tiktok.json
uv run --locked python -m json.tool data/failed/transcription/tiktok.json
```

Files appear only when there are records to save. A platform-provided ASR track is native subtitle evidence with provider-generated text. Local whisper.cpp inference records method whisper in the same transcript envelope. Phase 13H.2 [uses clean transcripts in extraction](ai_extraction.md#preview-transcript-enhanced-extraction), joined by source and exact source ID. The timestamped segments remain available for locating structured evidence citations.

## Local audio and video

The optional backend is whisper.cpp. Its CLI supports Apple Silicon, CPU and Metal, multilingual decoding and timestamped output. A separate binary keeps the Python 3.12–3.13 uv environment small. The multilingual base model is a conservative starting point for English and French. OpenAI Whisper uses PyTorch. Faster-whisper uses CTranslate2 and PyAV. Both are reasonable Python integrations, but neither is needed by this implementation. [whisper.cpp model sizes and memory](https://github.com/ggml-org/whisper.cpp#memory-usage) · [OpenAI Whisper](https://github.com/openai/whisper) · [faster-whisper](https://github.com/SYSTRAN/faster-whisper)

Deliberate macOS setup, including a model download, uses the following commands. Run them only when local transcription is wanted. Use a new destination when you already have a model. [Homebrew whisper-cpp](https://formulae.brew.sh/formula/whisper-cpp) · [Upstream converted models](https://huggingface.co/ggerganov/whisper.cpp/tree/main)

```sh
brew install whisper-cpp ffmpeg
mkdir -p models
curl --fail --location --output models/ggml-base.bin.part https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin
mv -n models/ggml-base.bin.part models/ggml-base.bin
whisper-cli --help
ffmpeg -version
WHISPER_ENABLED=true uv run --locked food-discovery extraction-config
```

Place authorized media at `data/media/<platform>/<source_id>.<extension>` or select one file with `--media` and a single source ID. Supported extensions are WAV, MP3, MP4, M4A, MOV, WebM, FLAC and Ogg. When multiple files match, select one explicitly. FFmpeg converts the first audio stream to mono 16 kHz PCM in a private temporary directory. One whisper-cli invocation processes the converted files. The original input stays in place. Each successful row records method, model name, language, retrieval time, text fingerprint and source-local timestamps.

```sh
uv run --locked food-discovery transcribe --source tiktok --method native --dry-run
WHISPER_ENABLED=true uv run --locked food-discovery transcribe --source tiktok --method auto --dry-run
WHISPER_ENABLED=true uv run --locked food-discovery transcribe --source tiktok --method whisper --source-ids "$video_id" --media "$media_file"
```

Set `video_id` to an existing raw record and `media_file` to its local file. `WHISPER_MODEL` is a model **file path** and defaults to `models/ggml-base.bin`. Native is the default method. Auto tries native first and can fall back to enabled local inference. A newly available native track can supersede a Whisper transcript. A forced Whisper attempt retains a valid native transcript. Missing or conflicting local files, decoder failures, unavailable tools, missing models and empty speech appear in the transcription diagnostics. A failed attempt preserves the last successful record. Dry runs inspect local metadata.

`AUTO_NATIVE_SUBTITLES=true` retrieves eligible saved TikTok tracks after collection persistence and Apify reconciliation. The default is false. Subtitle failure has a separate outcome and requires no repeat Actor dispatch. YouTube's availability flag and Instagram's public caption alone still provide no retrievable native segments.
