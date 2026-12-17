"""Xatolar ierarxiyasi va foydalanuvchiga tushunarli (o'zbekcha) xabarlar.

Har bir xato `code` (mashina uchun), `user_message` (foydalanuvchi uchun) va
`retryable` (qayta urinish mantiqiymi) maydonlariga ega.
"""

from __future__ import annotations

import re


class AppError(Exception):
    code = "INTERNAL"
    default_message = "Kutilmagan ichki xatolik yuz berdi. Birozdan keyin qayta urinib ko'ring."
    retryable = False

    def __init__(self, user_message: str | None = None, *, detail: str | None = None, retryable: bool | None = None):
        self.user_message = user_message or self.default_message
        self.detail = detail
        if retryable is not None:
            self.retryable = retryable
        super().__init__(detail or self.user_message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.user_message, "retryable": self.retryable}


# --- Kiritish (validatsiya) xatolari ---
class InvalidUrlError(AppError):
    code = "INVALID_URL"
    default_message = "Havola noto'g'ri. To'liq havolani yuboring, masalan: https://youtu.be/dQw4w9WgXcQ"


class ForbiddenUrlError(AppError):
    code = "FORBIDDEN_URL"
    default_message = "Bu manzildan yuklab olish taqiqlangan (ichki/lokal tarmoq manzili)."


class UnsupportedSiteError(AppError):
    code = "UNSUPPORTED_SITE"
    default_message = "Bu sayt qo'llab-quvvatlanmaydi yoki havolada video topilmadi."


class InvalidTimeRangeError(AppError):
    code = "INVALID_RANGE"
    default_message = (
        "Vaqt oralig'i noto'g'ri. Misollar: 1:20-2:35, 00:01:20-00:02:35, 80-155, 1m20s-2m35s"
    )


class RangeOutOfBoundsError(AppError):
    code = "RANGE_OUT_OF_BOUNDS"
    default_message = "Ko'rsatilgan vaqt video davomiyligidan tashqarida."


class ClipTooLongError(AppError):
    code = "CLIP_TOO_LONG"
    default_message = "Kesiladigan qism juda uzun."


class RateLimitedError(AppError):
    code = "RATE_LIMITED"
    default_message = "Juda ko'p so'rov yubordingiz. Bir daqiqadan keyin qayta urinib ko'ring."


# --- Manba (sayt) xatolari ---
class VideoUnavailableError(AppError):
    code = "VIDEO_UNAVAILABLE"
    default_message = "Video mavjud emas yoki o'chirilgan."


class PrivateVideoError(AppError):
    code = "PRIVATE_VIDEO"
    default_message = "Bu video yopiq (private). Faqat ochiq videolarni yuklab olish mumkin."


class AgeRestrictedError(AppError):
    code = "AGE_RESTRICTED"
    default_message = "Video yosh cheklovi ostida, uni avtorizatsiyasiz yuklab bo'lmaydi."


class GeoBlockedError(AppError):
    code = "GEO_BLOCKED"
    default_message = "Video serverimiz joylashgan mintaqada bloklangan."
    retryable = True  # boshqa proksi orqali o'tishi mumkin


class SourceBlockedError(AppError):
    code = "SOURCE_BLOCKED"
    default_message = "Sayt vaqtincha so'rovlarimizni cheklab qo'ydi. Birozdan keyin qayta urinamiz."
    retryable = True


class LiveStreamError(AppError):
    code = "LIVE_STREAM"
    default_message = "Jonli efir (live) hali tugamagan. Efir tugagach qayta urinib ko'ring."


class FormatUnavailableError(AppError):
    code = "FORMAT_UNAVAILABLE"
    default_message = "Video uchun mos format topilmadi."


class SourceTooLongError(AppError):
    code = "SOURCE_TOO_LONG"
    default_message = "Video juda uzun, uni to'liq yuklab bo'lmaydi. Kerakli qismini kesib oling."


class NetworkError(AppError):
    code = "NETWORK"
    default_message = "Saytga ulanib bo'lmadi (tarmoq xatosi). Qayta urinib ko'ramiz."
    retryable = True


class DownloadFailedError(AppError):
    code = "DOWNLOAD_FAILED"
    default_message = "Videoni yuklab olishda xatolik yuz berdi."
    retryable = True


# --- Ichki xatolar ---
class CutFailedError(AppError):
    code = "CUT_FAILED"
    default_message = "Videoni kesishda xatolik yuz berdi (FFmpeg)."


class FileTooLargeError(AppError):
    code = "FILE_TOO_LARGE"
    default_message = "Tayyor fayl juda katta."


class StorageFullError(AppError):
    code = "STORAGE_FULL"
    default_message = "Serverda joy yetarli emas. Administrator xabardor qilindi."
    retryable = True


class SearchFailedError(AppError):
    code = "SEARCH_FAILED"
    default_message = "Qidiruv amalga oshmadi. Birozdan keyin qayta urinib ko'ring."
    retryable = True


# yt-dlp xabar matni -> xato klassi. Tartib muhim: aniqroq naqshlar oldinda.
_YTDLP_PATTERNS: list[tuple[re.Pattern, type[AppError]]] = [
    (re.compile(r"unsupported url", re.I), UnsupportedSiteError),
    (re.compile(r"private video|video is private|is private|members[- ]only|join this channel", re.I), PrivateVideoError),
    (re.compile(r"confirm your age|age[- ]restricted|inappropriate for some users", re.I), AgeRestrictedError),
    (re.compile(r"available in your country|geo[- ]?restrict|available from your location|blocked it in your country", re.I), GeoBlockedError),
    (re.compile(r"not a bot|too many requests|http error 429|rate[- ]limit|captcha", re.I), SourceBlockedError),
    (re.compile(r"live event will begin|premieres in|this live event|is a live stream|is currently live", re.I), LiveStreamError),
    (re.compile(r"requested format is not available|no video formats found", re.I), FormatUnavailableError),
    (re.compile(r"video unavailable|this video is unavailable|has been removed|does not exist|http error 404|has been terminated|no longer available", re.I), VideoUnavailableError),
    (re.compile(r"http error 403|forbidden", re.I), SourceBlockedError),
    (re.compile(r"timed out|unable to download webpage|connection (reset|refused|aborted)|temporary failure in name resolution|failed to resolve|network is unreachable|\bssl\b", re.I), NetworkError),
]


def classify_ytdlp_error(message: str) -> AppError:
    """yt-dlp DownloadError/ExtractorError matnini aniq AppError'ga aylantiradi."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", message or "")
    for pattern, cls in _YTDLP_PATTERNS:
        if pattern.search(text):
            return cls(detail=text[:500])
    return DownloadFailedError(detail=text[:500])
