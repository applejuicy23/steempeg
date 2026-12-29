"""Export containers, codecs, presets, and FFmpeg argument helpers.

Pure logic — no Qt. Uses only encoders that ship with stock FFmpeg (no libfdk_aac).
"""
from __future__ import annotations


from steempeg.render.encode_speed import video_encoder_extra_args  # noqa: F401 — re-export
from steempeg.render.quality_presets import is_direct_copy_text

CONTAINERS = ("MP4", "MKV", "MOV", "WebM")

VIDEO_CODEC_ITEMS = (
    "H.265 (HEVC)",
    "H.264 (AVC)",
    "AV1",
    "VP9",
)

AUDIO_FORMATS = (
    "AAC",
    "MP3",
    "Opus",
    "FLAC",
    "WAV",
    "Copy",
)

OUTPUT_PRESETS = {
    "Share": {
        "container": "MP4",
        "codec": "H.264 (AVC)",
        "audio": "AAC",
    },
    "Edit": {
        "container": "MKV",
        "codec": "H.265 (HEVC)",
        "audio": "FLAC",
    },
    "Web": {
        "container": "WebM",
        "codec": "VP9",
        "audio": "Opus",
    },
}

# Strip these from user basename before appending the real extension.
KNOWN_OUTPUT_EXTENSIONS = (
    ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v",
    ".mp3", ".aac", ".m4a", ".wav", ".flac", ".opus", ".ogg",
)

_LOSSLESS_AUDIO = frozenset({"FLAC", "WAV", "Copy"})

_COPY_VIDEO_BY_CONTAINER: dict[str, frozenset[str]] = {
    "MP4": frozenset({"", "h264", "avc", "hevc", "h265", "av1", "mpeg4"}),
    "MOV": frozenset({"", "h264", "avc", "hevc", "h265", "prores", "mpeg4"}),
    "WebM": frozenset({"", "vp8", "vp9", "av1"}),
}

_COPY_AUDIO_BY_CONTAINER: dict[str, frozenset[str]] = {
    "MP4": frozenset({"aac", "mp3", "ac3", "eac3", "alac", "opus"}),
    "MOV": frozenset({"aac", "mp3", "alac", "ac3", "eac3"}),
    "WebM": frozenset({"opus", "vorbis"}),
}

_COPY_AUDIO_EXT_MAP: dict[str, str] = {
    "mp3": ".mp3",
    "opus": ".opus",
    "flac": ".flac",
    "vorbis": ".ogg",
    "aac": ".m4a",
    "alac": ".m4a",
}

_EXT_TO_CONTAINER: dict[str, str] = {
    ".mp4": "MP4",
    ".m4v": "MP4",
    ".mkv": "MKV",
    ".mov": "MOV",
    ".webm": "WebM",
}


def normalize_container(name: str) -> str:
    key = (name or "MP4").strip().upper()
    if key == "WEBM":
        return "WebM"
    if key in ("MP4", "MKV", "MOV"):
        return key
    return "MP4"


def output_extension(
    container: str,
    audio_only: bool,
    audio_format: str,
    *,
    source_audio_codec: str = "",
) -> str:
    """File extension for the final render path."""
    fmt = (audio_format or "AAC").strip()
    if audio_only:
        if fmt == "Copy":
            codec = (source_audio_codec or "").strip().lower()
            if codec.startswith("pcm_"):
                return ".wav"
            return _COPY_AUDIO_EXT_MAP.get(codec, ".m4a")
        return {
            "MP3": ".mp3",
            "AAC": ".aac",
            "Opus": ".opus",
            "FLAC": ".flac",
            "WAV": ".wav",
        }.get(fmt, ".aac")
    return {
        "MP4": ".mp4",
        "MKV": ".mkv",
        "MOV": ".mov",
        "WebM": ".webm",
    }.get(normalize_container(container), ".mp4")


def audio_needs_bitrate(audio_format: str) -> bool:
    return (audio_format or "").strip() not in _LOSSLESS_AUDIO


def _audio_codec_fits_container(container: str, audio_codec: str) -> bool:
    codec = (audio_codec or "").strip().lower()
    if not codec or container == "MKV":
        return True
    if container == "MOV" and codec.startswith("pcm_"):
        return True
    allowed = _COPY_AUDIO_BY_CONTAINER.get(container)
    return True if allowed is None else codec in allowed


def is_valid_output_combo(
    container: str,
    codec_text: str,
    audio_format: str,
    *,
    audio_only: bool = False,
    mute_audio: bool = False,
    stream_copy: bool = False,
    source_video_codec: str = "",
    source_audio_codec: str = "",
) -> bool:
    """Return False for container/codec/audio pairs FFmpeg cannot mux sanely.

    The video codec is always checked against the container; the audio format
    only matters when the render keeps an audio track.
    """
    c = normalize_container(container)
    codec = (codec_text or "").strip()
    audio = (audio_format or "AAC").strip()

    if audio_only:
        return audio in AUDIO_FORMATS

    if stream_copy:
        src_v = (source_video_codec or "").strip().lower()
        src_a = (source_audio_codec or "").strip().lower()
        if src_v or src_a:
            if c == "MKV":
                return True
            allowed_v = _COPY_VIDEO_BY_CONTAINER.get(c)
            if allowed_v is not None and src_v not in allowed_v:
                return False
            if not mute_audio and src_a and not _audio_codec_fits_container(c, src_a):
                return False
            return True
        # Original copies Steam DASH chunks (H.264 + AAC) — WebM cannot remux them.
        return c != "WebM"

    if c == "MP4" and "VP9" in codec:
        return False
    if c == "WebM" and ("H.264" in codec or "H.265" in codec or "HEVC" in codec.upper()):
        return False

    if mute_audio:
        return True

    if c == "MP4":
        return audio not in ("Opus", "FLAC", "WAV")

    if c == "WebM":
        # "Copy" keeps Steam's AAC track, which WebM cannot hold either.
        return audio not in ("AAC", "MP3", "FLAC", "WAV", "Copy")

    # MKV / MOV — permissive
    return True


def preferred_stream_copy_container(
    source_ext: str,
    source_video_codec: str = "",
    source_audio_codec: str = "",
    *,
    mute_audio: bool = False,
) -> str:
    """Pick a container compatible with stream-copying the given source codecs."""
    ext = (source_ext or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    preferred = _EXT_TO_CONTAINER.get(ext, "")
    candidates = [c for c in (preferred, "MP4", "WebM", "MKV") if c]
    seen: set[str] = set()
    for container in candidates:
        if container in seen:
            continue
        seen.add(container)
        if is_valid_output_combo(
            container,
            "",
            "Copy",
            mute_audio=mute_audio,
            stream_copy=True,
            source_video_codec=source_video_codec,
            source_audio_codec=source_audio_codec,
        ):
            return container
    return "MKV"


def is_original_video_export(quality: str, fps: str, audio_only: bool) -> bool:
    """Original video at source frame rate uses copy or local edge repair."""
    return not audio_only and is_direct_copy_text(quality) and "Target File" not in quality and "Original" in fps


def resolve_video_encoder(
    codec_text: str,
    base_encoder: str,
    available_av1: bool = True,
    *,
    container: str = "",
) -> str:
    """Map UI video codec + hardware encoder pick to ffmpeg -c:v name."""
    base = str(base_encoder or "libx264")
    codec = (codec_text or "").strip()

    if "VP9" in codec:
        return "libvpx-vp9"

    if base.endswith("_vaapi"):
        from steempeg.core.capabilities import vaapi_device, vaapi_software_encoder

        if "AV1" in codec:
            encoder = "av1_vaapi"
        elif "H.265" in codec or "HEVC" in codec.upper():
            encoder = "hevc_vaapi"
        else:
            encoder = "h264_vaapi"
        return encoder if vaapi_device(encoder) else vaapi_software_encoder(encoder)

    if "AV1" in codec:
        from steempeg.core.capabilities import hardware_av1_encoder

        # Probe the GPU. av1_nvenc on an RTX 20/30 fails the whole render.
        hardware = hardware_av1_encoder(base)
        if hardware:
            return hardware
        if available_av1:
            return "libsvtav1"
        return "libvpx-vp9" if normalize_container(container) == "WebM" else "libx264"

    if "H.265" in codec or "HEVC" in codec.upper():
        return (
            base.replace("h264_nvenc", "hevc_nvenc")
            .replace("h264_amf", "hevc_amf")
            .replace("h264_qsv", "hevc_qsv")
            .replace("libx264", "libx265")
            .replace("h264", "hevc")
        )

    return (
        base.replace("hevc_nvenc", "h264_nvenc")
        .replace("hevc_amf", "h264_amf")
        .replace("hevc_qsv", "h264_qsv")
        .replace("libx265", "libx264")
        .replace("hevc", "h264")
    )


def build_audio_args(audio_format: str, audio_bitrate_kbps: str, mute_audio: bool) -> str:
    """ffmpeg audio segment for a single render pass."""
    if mute_audio:
        return "-an"

    fmt = (audio_format or "AAC").strip()
    if fmt == "Copy":
        return "-c:a copy"
    if fmt == "MP3":
        return f"-c:a libmp3lame -b:a {audio_bitrate_kbps}"
    if fmt == "Opus":
        return f"-c:a libopus -b:a {audio_bitrate_kbps}"
    if fmt == "FLAC":
        return "-c:a flac"
    if fmt == "WAV":
        return "-c:a pcm_s16le"
    # AAC default — ffmpeg built-in encoder (not libfdk_aac)
    return f"-c:a aac -b:a {audio_bitrate_kbps}"
