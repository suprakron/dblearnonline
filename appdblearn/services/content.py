"""แสดงเนื้อหา Markdown และตรวจกิจกรรมโต้ตอบ"""
import random
import re
from urllib.parse import parse_qs, urlparse

import markdown
import nh3

TAGS = {"p", "br", "hr", "h2", "h3", "h4", "strong", "em", "code", "pre", "ul", "ol", "li", "blockquote",
        "table", "thead", "tbody", "tr", "th", "td", "a", "img", "kbd", "sub", "sup"}
ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title"}, "th": {"align"}, "td": {"align"}, "ol": {"start"}}


def render_md(text):
    # รายการย่อยที่เยื้อง 2-3 ช่องให้นับเป็นรายการย่อยด้วย (ไลบรารีต้องการ 4)
    text = re.sub(r"(?m)^ {2,3}(?=[-*] |\d+\. )", "    ", text or "")
    html = markdown.markdown(text, extensions=["tables", "sane_lists", "nl2br"])
    html = nh3.clean(html, tags=TAGS, attributes=ATTRS, url_schemes={"http", "https", "mailto"})
    return html.replace("<table>", '<div class="scroll"><table>').replace("</table>", "</table></div>")


def slides(text):
    return [render_md(part) for part in re.split(r"(?m)^---+\s*$", text or "") if part.strip()]


def youtube_id(url):
    parts = urlparse(url or "")
    host = (parts.hostname or "").replace("www.", "").replace("m.", "")
    video = ""
    if host == "youtu.be":
        video = parts.path.strip("/")
    elif host in ("youtube.com", "youtube-nocookie.com"):
        video = parse_qs(parts.query).get("v", [""])[0] or parts.path.rsplit("/", 1)[-1]
    return video if re.fullmatch(r"[\w-]{6,20}", video) else ""


def _lines(text):
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def parse_activity(page):
    """แปลงข้อความที่ครูพิมพ์เป็นโครงสร้างกิจกรรม ขึ้น ValueError ถ้ารูปแบบผิด"""
    lines = _lines(page.items)
    if page.kind == "choice":
        options = [line.lstrip("*").strip() for line in lines]
        correct = [i for i, line in enumerate(lines) if line.startswith("*")]
        if len(options) < 2 or len(correct) != 1:
            raise ValueError("ใส่ตัวเลือกบรรทัดละข้อ และใส่ * หน้าข้อที่ถูกเพียงข้อเดียว")
        return {"options": options, "correct": correct[0]}
    if page.kind in ("match", "drag"):
        sep = "=>" if page.kind == "drag" else "="
        pairs = [[p.strip() for p in line.split(sep, 1)] for line in lines]
        if len(pairs) < 2 or any(len(p) != 2 or not all(p) for p in pairs):
            raise ValueError("พิมพ์บรรทัดละคู่ เช่น " + ("รายการ => กลุ่ม" if page.kind == "drag" else "ซ้าย = ขวา"))
        targets = list(dict.fromkeys(p[1] for p in pairs))
        return {"pairs": pairs, "targets": targets}
    if page.kind == "practice":
        if not lines:
            raise ValueError("ใส่ขั้นตอนอย่างน้อย 1 บรรทัด")
        return {"steps": lines}
    return {}


def present_activity(page, seed):
    """ข้อมูลสำหรับหน้าจอ ไม่มีคำตอบที่ถูกปนไปด้วย"""
    data = parse_activity(page)
    if page.kind == "choice":
        return {"options": list(enumerate(data["options"]))}
    if page.kind in ("match", "drag"):
        targets = list(enumerate(data["targets"]))
        items = list(enumerate(p[0] for p in data["pairs"]))
        rng = random.Random(f"{seed}-{page.pk}")
        rng.shuffle(targets)
        if page.kind == "drag":
            rng.shuffle(items)
        return {"items": items, "targets": targets}
    return {"steps": list(enumerate(data["steps"]))}


def check_activity(page, answer):
    """คืนค่า (ถูกทั้งหมดไหม, ลำดับรายการที่ยังไม่ถูก)"""
    data = parse_activity(page)
    answer = answer if isinstance(answer, dict) else {}
    if page.kind == "choice":
        ok = str(answer.get("choice")) == str(data["correct"])
        return ok, []
    if page.kind in ("match", "drag"):
        wrong = [i for i, (_, target) in enumerate(data["pairs"])
                 if str(answer.get(str(i))) != str(data["targets"].index(target))]
        return not wrong, wrong
    wrong = [i for i in range(len(data["steps"])) if not answer.get(str(i))]
    return not wrong, wrong
