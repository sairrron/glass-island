"""Media values used even when the Windows media subsystem is disabled."""
import time
import dataclasses
from typing import Optional


@dataclasses.dataclass(frozen=True, slots=True)
class MediaInfo:
    """Immutable snapshot of the current media session."""

    available: bool = False          # False: no media session at all
    app_id: str = ""                 # SourceAppUserModelId, e.g. "Spotify.exe"
    title: str = ""
    artist: str = ""
    album: str = ""
    status: str = "unknown"          # playing | paused | stopped | unknown
    position: float = 0.0            # seconds, as of ``anchor``
    duration: Optional[float] = None  # seconds, None if unknown
    rate: float = 1.0                # playback rate (usually 1.0)
    anchor: float = 0.0              # time.monotonic() when position was sampled
    can_play_pause: bool = False
    can_play: bool = False
    can_pause: bool = False
    can_next: bool = False
    can_previous: bool = False
    thumbnail: Optional[bytes] = None  # raw image bytes (usually PNG/JPEG)
    thumbnail_type: str = ""           # MIME type reported by WinRT, may be ""
    session_count: int = 0
    can_seek: bool = False             # session advertises playback-position control
    seek_min: Optional[float] = None   # lowest seekable position, seconds from start
    seek_max: Optional[float] = None   # highest seekable position, seconds from start

    @property
    def is_playing(self) -> bool:
        return self.status == "playing"

    def position_at(self, now: Optional[float] = None) -> float:
        """Estimated position in seconds at monotonic time ``now``."""
        if not self.available:
            return 0.0
        if now is None:
            now = time.monotonic()
        pos = self.position
        if self.is_playing:
            pos += max(0.0, now - self.anchor) * (self.rate or 1.0)
        if self.duration is not None:
            pos = min(pos, self.duration)
        return max(0.0, pos)

    def progress_at(self, now: Optional[float] = None) -> Optional[float]:
        """Fraction 0..1 for a progress bar, or None if duration is unknown."""
        if not self.duration:
            return None
        return min(1.0, self.position_at(now) / self.duration)


EMPTY = MediaInfo()
