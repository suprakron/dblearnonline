"""ส่งออกตารางเป็น Excel, CSV และ PDF ภาษาไทย"""
import csv
import io
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone
from django.contrib.staticfiles import finders
from fpdf import FPDF
from fpdf.fonts import FontFace
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def _safe(value):
    """กันข้อความที่ผู้ใช้กรอกกลายเป็นสูตรใน Excel"""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _download(content, kind, name):
    response = HttpResponse(content, content_type=kind)
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


def to_xlsx(sheets, name):
    book = Workbook()
    book.remove(book.active)
    for title, head, body in sheets:
        sheet = book.create_sheet(title[:31])
        sheet.append(head)
        for row in body:
            sheet.append([float(v) if isinstance(v, Decimal) else _safe(v) for v in row])
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="7B1E24")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.freeze_panes = "A2"
        for i, label in enumerate(head, 1):
            widest = max([len(str(label)) * 0.8] + [len(str(r[i - 1])) for r in body if r[i - 1] is not None])
            sheet.column_dimensions[get_column_letter(i)].width = min(max(widest + 2, 9), 40)
    out = io.BytesIO()
    book.save(out)
    return _download(out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     name + ".xlsx")


def to_csv(sheets, name):
    """CSV มีได้ตารางเดียว จึงส่งออกตารางแรก"""
    _, head, body = sheets[0]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(head)
    writer.writerows([["" if v is None else _safe(v) for v in row] for row in body])
    return _download("\ufeff" + out.getvalue(), "text/csv; charset=utf-8", name + ".csv")


class _Report(FPDF):
    def footer(self):
        self.set_y(-10)
        self.set_font("Sarabun", size=9)
        self.cell(0, 5, f"หน้า {self.page_no()} จาก {{nb}}", align="R")


def _wrap_head(label):
    """ภาษาไทยไม่เว้นวรรค จึงกำหนดจุดขึ้นบรรทัดของหัวตารางเอง ไม่ให้ตัดกลางคำ"""
    for word in ("รหัส", "ก่อน", "หลัง", "ทดสอบ", "ใบงาน", "ร้อยละ", "ผล", "ความ", "วันที่", "เวลา", "คะแนน", "รวม", "ทักษะ"):
        if label.startswith(word) and label != word:
            label = word + "\n" + label[len(word):].strip()
            break
    return label.replace(" (", "\n(").replace("ก้าวหน้า", "ก้าว\nหน้า").replace("DB Buddy", "DB\nBuddy")


def _widths(pdf, head, body):
    """กว้างพอดีข้อความ คอลัมน์ที่ยาวเกินกำหนดให้ขึ้นบรรทัดใหม่ในช่อง แล้วขยายให้เต็มหน้า"""
    pdf.set_font(style="B")
    widths = [max(pdf.get_string_width(part) for part in h.split("\n")) for h in head]
    pdf.set_font(style="")
    for row in body:
        widths = [max(w, pdf.get_string_width("-" if v is None else str(v))) for w, v in zip(widths, row)]
    limit = 90 if len(head) <= 14 else 45
    widths = [min(w, limit) + 2.4 for w in widths]
    spare = pdf.epw - sum(widths)
    if spare < 0:
        longest = widths.index(max(widths))
        widths[longest] = max(widths[longest] + spare, 18)
        spare = max(pdf.epw - sum(widths), 0)
    return [w + spare / len(widths) for w in widths]


def to_pdf(sheets, name, title):
    pdf = _Report(orientation="L", format="A4")
    pdf.add_font("Sarabun", "", finders.find("fonts/Sarabun-Regular.ttf"))
    pdf.add_font("Sarabun", "B", finders.find("fonts/Sarabun-Bold.ttf"))
    pdf.set_text_shaping(True)
    pdf.set_auto_page_break(True, 12)
    pdf.set_margins(8, 10)
    now = timezone.localtime()
    for caption, head, body in sheets:
        pdf.add_page()
        pdf.set_font("Sarabun", "B", 15)
        pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Sarabun", size=10)
        pdf.cell(0, 6, f"{caption}   ออกรายงาน {now.day}/{now.month}/{now.year + 543} {now:%H:%M} น.",
                 new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)
        pdf.set_font("Sarabun", size=6.2 if len(head) > 14 else 9)
        if len(head) > 14:
            # ห้องและกลุ่มอยู่ในชื่อรายงานแล้ว ตัดออกเพื่อให้พอดีกระดาษ A4
            keep = [i for i, h in enumerate(head) if h not in ("ห้อง", "กลุ่ม")]
            head, body = [_wrap_head(head[i]) for i in keep], [[row[i] for i in keep] for row in body]
        widths = _widths(pdf, head, body)
        with pdf.table(col_widths=widths, text_align="LEFT", line_height=pdf.font_size * 1.55,
                       headings_style=FontFace(emphasis="BOLD", color=255, fill_color=(123, 30, 36))) as table:
            for line in [head] + body:
                row = table.row()
                for value in line:
                    row.cell("-" if value is None else str(value))
    return _download(bytes(pdf.output()), "application/pdf", name + ".pdf")


def export(fmt, sheets, name, title):
    if fmt == "xlsx":
        return to_xlsx(sheets, name)
    if fmt == "csv":
        return to_csv(sheets, name)
    return to_pdf(sheets, name, title)
