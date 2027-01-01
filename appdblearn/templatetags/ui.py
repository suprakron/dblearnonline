import re

from django import template
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()
MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]

ICONS = {
    "home": "M3 11l9-8 9 8M5 9v12h14V9M10 21v-6h4v6",
    "book": "M4 5a2 2 0 012-2h14v16H6a2 2 0 00-2 2zM4 19V5M20 19v2H6",
    "chart": "M4 20V10M10 20V4M16 20v-7M21 20H3",
    "chat": "M4 4h16v12H9l-5 4z",
    "user": "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21c0-4 4-6 8-6s8 2 8 6",
    "users": "M9 11a4 4 0 100-8 4 4 0 000 8zM2 20c0-4 3-6 7-6s7 2 7 6M17 4a4 4 0 010 7M18 14c3 .5 4 2.500 4 6",
    "check": "M4 12l5 5L20 6",
    "lock": "M6 11h12v10H6zM8 11V7a4 4 0 018 0v4",
    "clock": "M12 21a9 9 0 100-18 9 9 0 000 18zM12 7v5l3 2",
    "file": "M6 2h8l5 5v15H6zM14 2v5h5",
    "upload": "M12 16V4M7 9l5-5 5 5M4 20h16",
    "download": "M12 4v12M7 11l5 5 5-5M4 20h16",
    "gear": "M12 15a3 3 0 100-6 3 3 0 000 6zM12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2",
    "menu": "M3 6h18M3 12h18M3 18h18",
    "x": "M5 5l14 14M19 5L5 19",
    "left": "M15 5l-7 7 7 7",
    "right": "M9 5l7 7-7 7",
    "send": "M3 11l18-8-7 18-3-8z",
    "table": "M3 4h18v16H3zM3 10h18M9 10v10",
    "shield": "M12 2l8 3v6c0 6-4 9-8 11-4-2-8-5-8-11V5z",
    "flask": "M9 3h6M10 3v6L4 20h16L14 9V3M7 15h10",
    "pen": "M4 20l1-5L16 4l4 4L9 19z",
    "out": "M14 4H5v16h9M10 12h11M17 8l4 4-4 4",
    "key": "M8 20a5 5 0 100-10 5 5 0 000 10zM11.500 11.500L20 3M16 7l3 3",
    "laptop": "M5 4h14v11H5zM2 19h20",
    "alert": "M12 3l10 18H2zM12 10v5M12 18v.5",
}


@register.simple_tag
def icon(name, size=20):
    return format_html('<svg class="i" width="{}" height="{}" viewBox="0 0 24 24" aria-hidden="true"><path d="{}"/></svg>',
                       size, size, ICONS[name])


@register.filter
def thdate(value):
    if not value:
        return "-"
    if hasattr(value, "hour"):
        value = timezone.localtime(value)
    return f"{value.day} {MONTHS[value.month - 1]} {value.year + 543}"


@register.filter
def thtime(value):
    if not value:
        return "-"
    return f"{thdate(value)} {timezone.localtime(value):%H:%M} น."


@register.filter
def dash(value):
    return "–" if value is None or value == "" else value


@register.filter
def hm(seconds):
    minutes = round((seconds or 0) / 60)
    return f"{minutes // 60} ชม. {minutes % 60} น." if minutes >= 60 else f"{minutes} นาที"


@register.filter
def percent_of(value, total):
    return round(value * 100 / total) if total else 0


@register.filter
def mb(size):
    return f"{size / 1048576:.1f} MB" if size >= 104858 else f"{max(1, round(size / 1024))} KB"


@register.filter
def paragraphs(text):
    """ข้อความธรรมดาเป็นย่อหน้า โดย escape ทุกส่วน"""
    parts = [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return mark_safe("".join(format_html("<p>{}</p>", p.strip()) for p in parts).replace("\n", "<br>"))


@register.inclusion_tag("dblearn/_fields.html")
def fields(form):
    return {"form": form}


@register.filter
def initial(name):
    """ตัวอักษรแรกของชื่อ ข้ามสระหน้าเพราะยืนเดี่ยวไม่ได้"""
    return next((c for c in str(name) if c.isalnum() and c not in "เแโใไ"), "?").upper()
