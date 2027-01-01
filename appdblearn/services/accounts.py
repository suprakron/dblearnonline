"""รายชื่อ อนุมัติบัญชี ยืนยันอีเมล และรหัสใช้ครั้งเดียว"""
import csv
import io
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from ..models import (AccountCode, AccountStatus, ResearchGroup, Role, RosterEntry, StudentProfile, CustomUser)

CODE_HOURS = {"activate": 24 * 14, "recover": 24}
HEADS = {
    "student_code": ["รหัสนักเรียน", "รหัส", "student_code", "code"],
    "prefix": ["คำนำหน้า", "prefix"],
    "first_name": ["ชื่อ", "first_name"],
    "last_name": ["นามสกุล", "สกุล", "last_name"],
    "group": ["กลุ่มวิจัย", "กลุ่ม", "group"],
}


def read_table(upload):
    """อ่าน .csv หรือ .xlsx เป็นรายการแถว"""
    if upload.size > 5 * 1024 * 1024:
        raise ValueError("ไฟล์รายชื่อใหญ่เกิน 5 MB")
    name = upload.name.lower()
    if name.endswith(".xlsx"):
        try:
            sheet = load_workbook(upload, read_only=True, data_only=True).active
            rows = [["" if v is None else str(v).strip() for v in row] for row in sheet.iter_rows(values_only=True)]
        except Exception:
            raise ValueError("เปิดไฟล์ Excel ไม่ได้ ให้บันทึกเป็น .xlsx ใหม่")
    elif name.endswith(".csv"):
        raw = upload.read()
        for encoding in ("utf-8-sig", "cp874"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("อ่านตัวอักษรในไฟล์ CSV ไม่ได้ ให้บันทึกเป็น CSV UTF-8")
        rows = [[v.strip() for v in row] for row in csv.reader(io.StringIO(text))]
    else:
        raise ValueError("รับไฟล์ .csv หรือ .xlsx")
    return [r for r in rows if any(r)]


@transaction.atomic
def import_roster(classroom, upload):
    rows = read_table(upload)
    if not rows:
        raise ValueError("ไฟล์ว่างเปล่า")
    head = [h.lower() for h in rows[0]]
    where = {key: next((head.index(n) for n in names if n in head), None) for key, names in HEADS.items()}
    lost = [HEADS[k][0] for k in ("student_code", "first_name", "last_name") if where[k] is None]
    if lost:
        raise ValueError("ไม่พบหัวคอลัมน์: " + ", ".join(lost))
    groups = {label: value for value, label in ResearchGroup.choices}
    groups.update({value: value for value in ResearchGroup.values})
    added = updated = 0
    for line, row in enumerate(rows[1:], 2):
        def get(key):
            i = where[key]
            return row[i] if i is not None and i < len(row) else ""

        code = get("student_code")
        if code.endswith(".0"):
            code = code[:-2]
        if not (code and get("first_name") and get("last_name")):
            raise ValueError(f"แถวที่ {line}: รหัส ชื่อ หรือนามสกุลว่าง")
        group = groups.get(get("group"), None) if get("group") else classroom.research_group
        if group is None:
            raise ValueError(f"แถวที่ {line}: ไม่รู้จักกลุ่มวิจัย “{get('group')}”")
        other = RosterEntry.objects.filter(student_code=code).exclude(classroom=classroom).first()
        if other:
            raise ValueError(f"แถวที่ {line}: รหัส {code} อยู่ในห้อง {other.classroom} แล้ว")
        _, created = RosterEntry.objects.update_or_create(student_code=code, defaults={
            "classroom": classroom, "prefix": get("prefix"), "first_name": get("first_name"),
            "last_name": get("last_name"), "research_group": group})
        added, updated = added + created, updated + (not created)
    return added, updated


def _same(a, b):
    return "".join((a or "").split()).lower() == "".join((b or "").split()).lower()


def roster_check(student):
    """เทียบข้อมูลที่สมัครกับรายชื่อ คืนรายการที่ไม่ตรง (ว่าง = ตรงทั้งหมด)"""
    entry = RosterEntry.objects.filter(student_code=student.student_code).select_related("classroom").first()
    if not entry:
        return ["ไม่พบรหัสนี้ในรายชื่อที่นำเข้า"]
    problems = []
    if not (_same(entry.first_name, student.user.first_name) and _same(entry.last_name, student.user.last_name)):
        problems.append(f"ชื่อในรายชื่อคือ {entry.first_name} {entry.last_name}")
    if entry.classroom_id != student.classroom_id:
        problems.append(f"รายชื่ออยู่ห้อง {entry.classroom}")
    return problems


def approve(student):
    entry = RosterEntry.objects.filter(student_code=student.student_code).first()
    student.research_group = entry.research_group if entry else student.classroom.research_group
    student.save(update_fields=["research_group"])
    student.user.status, student.user.review_note = AccountStatus.ACTIVE, ""
    student.user.save(update_fields=["status", "review_note"])


# ---------- รหัสใช้ครั้งเดียว ----------

def issue_code(code, by):
    """ออกรหัสจริง คืนข้อความครั้งเดียว ฐานข้อมูลเก็บเฉพาะแฮช"""
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    plain = "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
    AccountCode.objects.filter(user=code.user, used_at=None).exclude(pk=code.pk).delete()
    code.code_hash = make_password(plain)
    code.issued_by = by
    code.failed_count = 0
    code.expires_at = timezone.now() + timedelta(hours=CODE_HOURS[code.purpose])
    code.save()
    return plain


def redeem(student_code, plain):
    """ตรวจรหัสใช้ครั้งเดียว คืน AccountCode หรือ None ผิดครบ 8 ครั้งรหัสใช้ไม่ได้"""
    code = AccountCode.objects.filter(
        user__student_profile__student_code=student_code.strip(), used_at=None, expires_at__gt=timezone.now(),
        failed_count__lt=8, user__is_active=True).exclude(code_hash="").select_related("user").first()
    if not code:
        return None
    if check_password(plain.strip().upper().replace(" ", ""), code.code_hash):
        return code
    code.failed_count += 1
    code.save(update_fields=["failed_count"])
    return None


@transaction.atomic
def create_from_roster(classroom, by):
    """สร้างบัญชีให้รายชื่อที่ยังไม่มีบัญชี คืน [(รายชื่อ, รหัสเปิดใช้)]"""
    taken = set(StudentProfile.objects.values_list("student_code", flat=True))
    result = []
    for entry in classroom.roster.all():
        if entry.student_code in taken or CustomUser.objects.filter(username=entry.student_code).exists():
            continue
        user = CustomUser(username=entry.student_code, prefix=entry.prefix, first_name=entry.first_name,
                          last_name=entry.last_name, role=Role.STUDENT)
        user.set_unusable_password()
        user.save()
        StudentProfile.objects.create(user=user, student_code=entry.student_code, classroom=classroom,
                                      research_group=entry.research_group)
        code = AccountCode.objects.create(user=user, purpose="activate", requested_by=by)
        result.append((entry, issue_code(code, by)))
    return result


# ---------- อีเมล ----------

def send_verification(request, user):
    token = signing.dumps({"u": user.pk, "e": user.email}, salt="verify-email")
    link = request.build_absolute_uri(reverse("verify_email", args=[token]))
    try:
        send_mail("ยืนยันอีเมล DB Learning Online",
                  f"กดลิงก์นี้เพื่อยืนยันอีเมลสำหรับกู้รหัสผ่าน (ใช้ได้ 3 วัน)\n\n{link}\n\nถ้าคุณไม่ได้สมัคร ไม่ต้องทำอะไร",
                  settings.DEFAULT_FROM_EMAIL, [user.email])
        return True
    except OSError:
        return False


def verify_email(token):
    try:
        data = signing.loads(token, salt="verify-email", max_age=3 * 86400)
    except signing.BadSignature:
        return None
    user = CustomUser.objects.filter(pk=data["u"], email=data["e"]).first()
    if user:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    return user
