"""Plain-language explanations for REDCap answers to a data import.

REDCap answers in English and often wraps the reason in HTTP and JSON noise. The user
gets a short Turkish explanation of what to do, and the server's own words as detail.
"""

from __future__ import annotations

import json
import re
from typing import Any

DETAIL_LIMIT = 600


def redcap_error_text(raw: Any) -> str:
    """The server's own message, without the HTTP wrapper around it."""
    text = str(raw or "").strip()
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            payload = json.loads(match.group(0))
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("error"):
            return str(payload["error"]).strip()
    return re.sub(r"^REDCap API request failed(?: with HTTP \d+)?:\s*", "", text).strip()


def explain_import_error(raw: Any) -> dict[str, str]:
    detail = redcap_error_text(raw)
    low = detail.lower()
    whole = str(raw or "").lower()
    if "data access group" in low or re.search(r"\bdag\b", low):
        reason, message = (
            "dag",
            "Bu kayıt REDCap'te sizin veri erişim gruplarınızdan birinde değil, bu yüzden sunucu değişikliği kabul etmiyor. "
            "Kaydın grubunu REDCap'te kontrol edin ya da bu bilgisayardaki değişiklikleri geri alın.",
        )
    elif "not found in the project" in low or "were not found" in low or "do not exist" in low:
        reason, message = (
            "fields",
            "Değiştirdiğiniz alanlardan bazıları REDCap projesinde artık yok; formlar sunucuda değişmiş olabilir. "
            "Ayarlar > REDCap bağlantısı bölümünden “Form tanımlarını yenile”yi kullanın.",
        )
    elif "secondary unique field" in low:
        # The project's second unique field (often the hospital's patient number) already holds
        # this value in another record; the same patient may have been entered twice.
        named = re.search(r'i\.e\.\s*"+([A-Za-z0-9_]+)"+', detail)
        field = f" ({named.group(1)})" if named else ""
        reason, message = (
            "duplicate",
            f"Bu kayda girilen hasta numarası{field} REDCap'te başka bir kayıtta zaten var; bu alanda aynı değer iki kayıtta olamaz. "
            "Aynı hasta iki kez girilmiş olabilir: numarayı kontrol edin ya da hastanın diğer kaydını kullanın.",
        )
    elif "lock" in low:
        reason, message = ("locked", "Form REDCap'te kilitli. Kilit açılmadan değiştirilemez.")
    elif "privilege" in low or "permission" in low or "http 403" in whole:
        reason, message = (
            "rights",
            "REDCap API anahtarınızın veri gönderme (API Import) yetkisi yok. Proje yöneticinizden bu yetkiyi isteyin.",
        )
    elif "event" in low and ("not valid" in low or "invalid" in low or "not designated" in low):
        reason, message = (
            "event",
            "Değişikliğin ait olduğu olay (event) REDCap projesindeki tanımla uyuşmuyor. Form tanımlarını yenileyip tekrar deneyin.",
        )
    elif "repeat" in low:
        reason, message = (
            "repeat",
            "Tekrarlanan form ya da olay bilgisi REDCap'in beklediğiyle uyuşmuyor. Kayıtları eşitleyin (form tanımları da yenilenir) ve tekrar gönderin.",
        )
    elif "could not be validated" in low or "not a valid" in low or "invalid" in low or "out of range" in low:
        reason, message = (
            "value",
            "Bazı değerler REDCap'in beklediği biçimde değil (tarih, sayı ya da seçenek). Ayrıntıdaki alanları düzeltip tekrar gönderin.",
        )
    elif any(word in whole for word in ("timed out", "timeout", "urlopen", "connection", "nodename", "name or service")):
        reason, message = ("network", "REDCap sunucusuna ulaşılamadı. İnternet bağlantınızı kontrol edip tekrar deneyin.")
    else:
        reason, message = ("other", "REDCap değişikliği kabul etmedi.")
    return {"reason": reason, "message": message, "detail": detail[:DETAIL_LIMIT]}
