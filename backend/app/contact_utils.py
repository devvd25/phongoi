"""Chuẩn hóa SĐT Việt Nam, nhận diện Zalo (Phương án 1A) và che số cho khách chưa đăng nhập."""

from __future__ import annotations

import re

# Đầu số di động 10 số Việt Nam hợp lệ sau chuyển đổi 11->10 số: 03x, 05x, 07x, 08x, 09x
_MOBILE_CLEAN_RE = re.compile(r"^0(?:3[2-9]|5[25689]|7[06-9]|8[1-9]|9[0-9])\d{7}$")
_LANDLINE_CLEAN_RE = re.compile(r"^(?:02\d{8,9}|1[89]00\d{4,6})$")

# Link zalo.me/<sdt_hoac_id>
_ZALO_LINK_RE = re.compile(r"https?://(?:www\.)?zalo\.me/([+0-9A-Za-z._-]+)", re.I)

# Từ khóa xác nhận người đăng có dùng Zalo
_ZALO_KEYWORD_RE = re.compile(r"(?<![a-z0-9])(?:zalo|zl)(?![a-z0-9])", re.I)

# Mẫu giá tiền dạng 12.500.000 hoặc 2,500,000 để không nhầm với SĐT
_CURRENCY_DOTS_RE = re.compile(
    r"(?<!\d)\d{1,3}(?:[.,]\d{3}){2,}(?:\s*(?:đ|đồng|vnd|vnđ|d|/tháng|/th))?(?!\d)",
    re.I,
)

# Ứng viên SĐT trong văn bản (hỗ trợ +84, 84, dấu chấm/cách/gạch/sao và chữ O/o thay số 0)
_PHONE_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Za-z])"
    r"(?:\+?84|0|O|o)"
    r"(?:[\s.\-*_]*[0-9Oo]){7,11}"
    r"(?![0-9])"
)

_HOTLINE_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Za-z])1[89]00(?:[\s.\-]*\d){4,6}(?![0-9])"
)

_HONORIFIC_PAREN_RE = re.compile(
    r"\(\s*((?:Anh|Chị|Cô|Chú|Bác|Mr\.?|Ms\.?|Mrs\.?)\s+[A-ZÀ-ỸĐ][A-Za-zÀ-ỹĐđ\s]{0,28})\s*\)",
    re.I,
)
_HONORIFIC_AFTER_CUE_RE = re.compile(
    r"(?:gặp|liên\s+hệ|lh|chính\s+chủ)\s*(?:ngay|trực\s+tiếp|zalo|sđt|sdt|:|-|\d|\s)*?"
    r"((?:Anh|Chị|Cô|Chú|Bác)\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+)?)",
    re.I,
)

_VN_SPOKEN_DIGITS: dict[str, str] = {
    "không": "0",
    "khong": "0",
    "một": "1",
    "mốt": "1",
    "mot": "1",
    "hai": "2",
    "ba": "3",
    "bốn": "4",
    "bon": "4",
    "tư": "4",
    "tu": "4",
    "năm": "5",
    "nam": "5",
    "lăm": "5",
    "lam": "5",
    "sáu": "6",
    "sau": "6",
    "bảy": "7",
    "bẩy": "7",
    "bay": "7",
    "tám": "8",
    "tam": "8",
    "chín": "9",
    "chin": "9",
}
_VN_SPOKEN_RE = re.compile(
    r"\b(" + "|".join(sorted(_VN_SPOKEN_DIGITS, key=len, reverse=True)) + r")\b",
    re.I,
)
_CONTACT_CUE_SEGMENT_RE = re.compile(
    r"(?:liên\s*hệ|lien\s*he|lh|sđt|sdt|gọi|goi|alo|call|zalo|zl|chính\s*chủ|chinh\s*chu)[^.\n]{0,85}",
    re.I,
)


def _replace_spoken_digits(segment: str) -> str:
    return _VN_SPOKEN_RE.sub(lambda m: _VN_SPOKEN_DIGITS[m.group(1).lower()], segment)


def is_phone_grounded_in_text(phone: str | None, text: str | None) -> bool:
    """Kiểm chứng SĐT do LLM đề xuất thực sự có bằng chứng chữ số/chữ viết trong bài đăng gốc (chống ảo giác 100%)."""
    clean, kind = normalize_vn_phone(phone)
    if not clean or kind == "none" or not text:
        return False
    scrubbed = _CURRENCY_DOTS_RE.sub(" ", text)
    deobf = _replace_spoken_digits(scrubbed).translate(str.maketrans({"O": "0", "o": "0"}))
    evidence_digits = re.sub(r"\D", "", deobf)
    return clean[-6:] in evidence_digits and clean[1:4] in evidence_digits


def normalize_vn_phone(raw: str | None) -> tuple[str | None, str]:
    """Chuẩn hóa SĐT Việt Nam về chuỗi chữ số thuần và phân loại ('mobile' | 'landline' | 'none')."""
    if not raw:
        return None, "none"
    s = str(raw).strip()
    if not s:
        return None, "none"
    if s.lower().startswith("tel:"):
        s = s[4:].strip()
    if m_zl := _ZALO_LINK_RE.search(s):
        s = m_zl.group(1)

    # Nếu chứa chuỗi che *** thì không coi là SĐT hợp lệ đầy đủ
    if "**" in s or "xx" in s.lower():
        return None, "none"

    # Đổi chữ O/o thành 0 rồi lọc chữ số và dấu +
    deobf = s.translate(str.maketrans({"O": "0", "o": "0"}))
    has_plus = deobf.lstrip().startswith("+")
    digits = re.sub(r"\D", "", deobf)
    if not digits:
        return None, "none"

    # Đổi mã quốc gia 84 -> 0
    if digits.startswith("84") and len(digits) in (11, 12):
        if has_plus or digits[2] in "235789":
            digits = "0" + digits[2:]

    if _MOBILE_CLEAN_RE.match(digits):
        return digits, "mobile"
    if _LANDLINE_CLEAN_RE.match(digits):
        return digits, "landline"
    return None, "none"


def format_phone(phone: str | None) -> str | None:
    """Định dạng SĐT dễ đọc cho giao diện: 0977112233 -> '0977 112 233'."""
    clean, kind = normalize_vn_phone(phone)
    if not clean:
        return None
    if kind == "mobile" and len(clean) == 10:
        return f"{clean[:4]} {clean[4:7]} {clean[7:]}"
    if len(clean) == 11 and clean.startswith("02"):
        return f"{clean[:4]} {clean[4:8]} {clean[8:]}"
    if len(clean) == 10 and clean.startswith("02"):
        return f"{clean[:3]} {clean[3:6]} {clean[6:]}"
    if clean.startswith(("1800", "1900")):
        return f"{clean[:4]} {clean[4:]}"
    return clean


def mask_phone(phone: str | None) -> str | None:
    """Che 3–4 số cuối cho khách chưa đăng nhập: 0977112233 -> '0977 112 ***'."""
    clean, kind = normalize_vn_phone(phone)
    if not clean:
        return None
    if kind == "mobile" and len(clean) == 10:
        return f"{clean[:4]} {clean[4:7]} ***"
    if len(clean) == 11 and clean.startswith("02"):
        return f"{clean[:4]} {clean[4:8]} ***"
    if len(clean) == 10 and clean.startswith("02"):
        return f"{clean[:3]} {clean[3:6]} ***"
    if clean.startswith(("1800", "1900")):
        return f"{clean[:4]} ***"
    return f"{clean[:-3]} ***" if len(clean) > 4 else "***"


def _extract_name_from_text(text: str) -> str | None:
    if not text:
        return None
    if m := _HONORIFIC_PAREN_RE.search(text):
        return re.sub(r"\s+", " ", m.group(1)).strip()[:120]
    if m := _HONORIFIC_AFTER_CUE_RE.search(text):
        return re.sub(r"\s+", " ", m.group(1)).strip()[:120]
    return None


def _scan_phones_in_text(text: str) -> list[tuple[str, str, int]]:
    """Trả về danh sách (clean_digits, kind, position) xuất hiện trong văn bản sau khi lọc giá tiền."""
    if not text:
        return []
    scrubbed = _CURRENCY_DOTS_RE.sub(" ", text)
    found: list[tuple[str, str, int]] = []
    seen: set[str] = set()

    for m in _PHONE_CANDIDATE_RE.finditer(scrubbed):
        token = m.group(0)
        # Bỏ qua số tiền kiểu 15.000.000 còn sót nếu có đúng 2 nhóm .000
        if re.match(r"^\d{1,3}(?:[.,]000){2,}$", token.strip()):
            continue
        clean, kind = normalize_vn_phone(token)
        if clean and clean not in seen:
            seen.add(clean)
            found.append((clean, kind, m.start()))

    for m in _HOTLINE_CANDIDATE_RE.finditer(scrubbed):
        clean, kind = normalize_vn_phone(m.group(0))
        if clean and clean not in seen:
            seen.add(clean)
            found.append((clean, kind, m.start()))

    # Giải mã SĐT viết trộn bằng chữ tiếng Việt ngay sau từ khóa liên hệ (VD: "LH: không chín không năm 123 bốn năm sáu")
    if not found:
        for seg_m in _CONTACT_CUE_SEGMENT_RE.finditer(scrubbed):
            decoded_seg = _replace_spoken_digits(seg_m.group(0))
            for pm in _PHONE_CANDIDATE_RE.finditer(decoded_seg):
                clean, kind = normalize_vn_phone(pm.group(0))
                if clean and clean not in seen:
                    seen.add(clean)
                    found.append((clean, kind, seg_m.start()))

    return found


def extract_contact_info(
    text: str | None,
    *,
    explicit_phone: str | None = None,
    explicit_zalo_url: str | None = None,
    explicit_name: str | None = None,
    explicit_has_zalo: bool | None = None,
) -> dict:
    """Trích xuất & chuẩn hóa thông tin liên hệ + trạng thái Zalo (Phương án 1A)."""
    body = text or ""

    # 1. Xác định link zalo.me tường minh (từ tham số hoặc từ nội dung)
    raw_zalo_link: str | None = None
    zalo_phone: str | None = None
    zalo_phone_kind = "none"

    if explicit_zalo_url and "zalo.me/" in explicit_zalo_url.lower():
        raw_zalo_link = explicit_zalo_url.strip()
        zalo_phone, zalo_phone_kind = normalize_vn_phone(raw_zalo_link)

    if not raw_zalo_link:
        if m_zl := _ZALO_LINK_RE.search(body):
            raw_zalo_link = f"https://zalo.me/{m_zl.group(1)}"
            zalo_phone, zalo_phone_kind = normalize_vn_phone(m_zl.group(1))

    # 2. Xác định SĐT ưu tiên: explicit_phone -> zalo_phone -> mobile trong text -> landline trong text
    phone: str | None = None
    kind = "none"

    if explicit_phone:
        phone, kind = normalize_vn_phone(explicit_phone)

    if not phone and zalo_phone:
        phone, kind = zalo_phone, zalo_phone_kind

    if not phone:
        candidates = _scan_phones_in_text(body)
        mobiles = [c for c in candidates if c[1] == "mobile"]
        landlines = [c for c in candidates if c[1] == "landline"]
        if mobiles:
            # Ưu tiên SĐT đứng gần từ khóa liên hệ/zalo nếu có nhiều số
            best = mobiles[0]
            for cand in mobiles:
                window = body[max(0, cand[2] - 35) : cand[2] + 25].lower()
                if any(k in window for k in ("zalo", "zl", "liên hệ", "lh", "sđt", "sdt", "gọi", "chính chủ")):
                    best = cand
                    break
            phone, kind = best[0], best[1]
        elif landlines:
            phone, kind = landlines[0][0], landlines[0][1]

    # 3. Tên người liên hệ
    clean_name = re.sub(r"\s+", " ", explicit_name).strip()[:120] if explicit_name and explicit_name.strip() else None
    if not clean_name:
        clean_name = _extract_name_from_text(body)

    # 4. Phân loại trạng thái Zalo theo Phương án 1A
    if explicit_has_zalo is False:
        return {
            "contact_phone": phone,
            "contact_name": clean_name,
            "has_zalo": False,
            "zalo_status": "none",
            "zalo_url": None,
        }

    if kind == "mobile" and phone:
        has_zalo_signal = bool(
            explicit_has_zalo is True
            or raw_zalo_link
            or _ZALO_KEYWORD_RE.search(body)
        )
        zalo_status = "confirmed" if has_zalo_signal else "probable"
        zalo_url = f"https://zalo.me/{phone}"
        return {
            "contact_phone": phone,
            "contact_name": clean_name,
            "has_zalo": True,
            "zalo_status": zalo_status,
            "zalo_url": zalo_url,
        }

    # Số bàn / tổng đài (0236..., 1900..., 1800...) hoặc không có SĐT
    if raw_zalo_link and not zalo_phone:
        # Trường hợp hiếm: link zalo.me rút gọn không chứa SĐT
        return {
            "contact_phone": phone,
            "contact_name": clean_name,
            "has_zalo": True,
            "zalo_status": "confirmed",
            "zalo_url": raw_zalo_link[:255],
        }

    return {
        "contact_phone": phone,
        "contact_name": clean_name,
        "has_zalo": False,
        "zalo_status": "none",
        "zalo_url": None,
    }


def redact_phones_for_guest(text: str | None) -> str:
    """Che mọi SĐT và link zalo.me trong mô tả bài đăng khi khách chưa đăng nhập."""
    if not text:
        return ""

    out = _ZALO_LINK_RE.sub(
        lambda m: f"zalo.me/{mask_phone(m.group(1)) or '***'}",
        text,
    )

    def _replace_cand(match: re.Match[str]) -> str:
        token = match.group(0)
        if _CURRENCY_DOTS_RE.fullmatch(token.strip()):
            return token
        clean, _ = normalize_vn_phone(token)
        if not clean:
            return token
        return mask_phone(clean) or "***"

    out = _PHONE_CANDIDATE_RE.sub(_replace_cand, out)
    out = _HOTLINE_CANDIDATE_RE.sub(_replace_cand, out)
    return out
