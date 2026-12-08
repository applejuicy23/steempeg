"""Startup preference shared by library image producers."""
from dataclasses import dataclass

KEY_LIBRARY_IMAGE_QUALITY = "library_image_quality"
LIBRARY_IMAGE_QUALITY_LABELS = (("high", "High"), ("medium", "Medium"), ("low", "Low"))


@dataclass(frozen=True)
class ImageQuality:
    key: str
    icon_edge: int
    poster_width: int
    poster_height: int
    jpeg_quality: int
    banner_width: int = 960
    banner_height: int = 310
    banner_jpeg_quality: int = 92

    def ffmpeg_args(self) -> list[str]:
        scale = (
            f"scale=w='min(iw,{self.poster_width})':h='min(ih,{self.poster_height})'"
            ":force_original_aspect_ratio=decrease"
        )
        return ["-vf", scale, "-q:v", str(self.jpeg_quality)]


IMAGE_QUALITIES = {
    "high": ImageQuality("high", 256, 960, 540, 2, banner_width=960, banner_height=310, banner_jpeg_quality=92),
    "medium": ImageQuality("medium", 96, 640, 360, 4, banner_width=640, banner_height=207, banner_jpeg_quality=85),
    "low": ImageQuality("low", 32, 320, 180, 7, banner_width=384, banner_height=124, banner_jpeg_quality=78),
}
_active_quality = IMAGE_QUALITIES["high"]


def normalize_library_image_quality(value: object) -> str:
    key = str(value).strip().lower()
    return key if key in IMAGE_QUALITIES else "high"


def set_library_image_quality(value: object) -> None:
    global _active_quality
    _active_quality = IMAGE_QUALITIES[normalize_library_image_quality(value)]


def library_image_quality() -> ImageQuality:
    return _active_quality
