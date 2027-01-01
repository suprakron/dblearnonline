"""รับไฟล์งาน กำหนดส่ง การส่งแก้ และการให้คะแนนพร้อมประวัติ"""
import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..models import ScoreLog, SkillTask, Submission, Work

SIGNATURES = {
    ".pdf": b"%PDF",
    ".docx": b"PK\x03\x04",
    ".accdb": b"\x00\x01\x00\x00Standard ACE DB",
}


def check_file(upload, extensions):
    ext = "." + upload.name.rsplit(".", 1)[-1].lower() if "." in upload.name else ""
    if ext not in extensions:
        raise ValueError(f"รับเฉพาะไฟล์ {' หรือ '.join(extensions)}")
    if upload.size > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"ไฟล์ใหญ่เกิน {settings.MAX_UPLOAD_MB} MB (ไฟล์นี้ {upload.size / 1048576:.1f} MB)")
    if upload.size == 0:
        raise ValueError("ไฟล์ว่างเปล่า")
    head = upload.read(32)
    upload.seek(0)
    if ext in SIGNATURES and not head.startswith(SIGNATURES[ext]):
        raise ValueError(f"เนื้อไฟล์ไม่ใช่ {ext} จริง ให้บันทึกใหม่จากโปรแกรมแล้วส่งอีกครั้ง")


def _store(work, upload, revision, late=False):
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return Submission.objects.create(work=work, revision=revision, file=upload, original_name=upload.name[:255],
                                     size=upload.size, sha256=digest.hexdigest(), is_late=late)


# ---------- ใบงานของหน่วย ----------

def worksheet_state(work, item, now=None):
    """สถานะการส่งใบงาน: code ใช้ตัดสินใจ, label ใช้แสดงผล"""
    now = now or timezone.now()
    first = work.first_file if work else None
    graded = bool(work and work.score is not None)
    state = {"due": item.due_at, "late_until": item.due_at + Work.LATE_WINDOW if item.due_at else None,
             "can_send": False, "can_revise": False, "late": bool(item.due_at and now > item.due_at)}
    if graded:
        code, label = "graded", "ตรวจแล้ว"
    elif first:
        code, label = "sent", "ส่งช้า รอตรวจ" if first.is_late else "ส่งแล้ว รอตรวจ"
    elif state["late_until"] and now > state["late_until"]:
        code, label = "review", "รอครูตรวจสอบ"
    else:
        code, label = "missing", "ยังไม่ส่ง"
        state["can_send"] = item.is_open
    if work and work.returned_at and graded:
        state["revise_until"] = work.returned_at + Work.REVISE_WINDOW
        if not work.revised_file and first:
            state["can_revise"] = now <= state["revise_until"]
            label = "ตรวจแล้ว ส่งแก้เพื่อฝึกได้" if state["can_revise"] else label
        elif work.revised_file:
            label = "ตรวจแล้ว และส่งฉบับแก้แล้ว"
    state.update(code=code, label=label)
    return state


@transaction.atomic
def submit_worksheet(student, item, upload):
    work, _ = Work.objects.get_or_create(student=student, lesson=item.lesson)
    state = worksheet_state(work, item)
    if not (state["can_send"] or state["can_revise"]):
        raise ValueError("ปิดรับงานนี้แล้ว")
    check_file(upload, item.lesson.extensions)
    if state["can_send"]:
        return _store(work, upload, 0, late=state["late"])
    return _store(work, upload, 1)


# ---------- ประเมินทักษะ ----------

def skill_closed(work):
    now = timezone.now()
    if work.resend_until and now <= work.resend_until:
        return False
    return bool(work.deadline and now > work.deadline)


def skill_can_send(work):
    now = timezone.now()
    if not work or not work.started_at or work.score is not None:
        return False
    if work.resend_until and now <= work.resend_until:
        return True
    return now <= work.deadline and not work.submissions.all()


@transaction.atomic
def start_skill(student):
    task = SkillTask.objects.first()
    work, _ = Work.objects.get_or_create(student=student, lesson=None)
    if not work.started_at and work.score is None:
        work.started_at = timezone.now()
        work.deadline = work.started_at + timedelta(minutes=task.time_limit)
        work.save(update_fields=["started_at", "deadline"])
    return work


@transaction.atomic
def submit_skill(work, upload):
    if not skill_can_send(work):
        raise ValueError("หมดเวลาหรือส่งงานแล้ว")
    check_file(upload, [".accdb"])
    last = work.submissions.order_by("-revision").first()
    saved = _store(work, upload, max(2, last.revision + 1) if last else 0)
    if work.resend_until:
        work.resend_until = None
        work.save(update_fields=["resend_until"])
    return saved


@transaction.atomic
def allow_resend(work, minutes, reason, by):
    if work.score is not None:
        raise ValueError("ให้คะแนนแล้ว เปิดส่งซ้ำไม่ได้")
    if not work.started_at:
        raise ValueError("นักเรียนยังไม่เริ่มประเมินทักษะ")
    work.resend_until = timezone.now() + timedelta(minutes=minutes)
    work.save(update_fields=["resend_until"])
    ScoreLog.objects.create(student=work.student, item="ประเมินทักษะ", old="ปิดรับไฟล์",
                            new=f"อนุญาตส่งไฟล์เดิมซ้ำ {minutes} นาที", reason=reason, by=by)


# ---------- ให้คะแนน ----------

def _need_reason(reason, why):
    if not reason.strip():
        raise ValueError(f"ระบุเหตุผล: {why}")


@transaction.atomic
def grade_worksheet(work, item, score, by, feedback="", criteria_met=None, reason="", machine=False, send_back=False):
    if not 0 <= score <= work.full_score:
        raise ValueError(f"คะแนนต้องอยู่ระหว่าง 0 ถึง {work.full_score}")
    has_file = bool(work.first_file)
    if not has_file and not machine and worksheet_state(work, item)["code"] == "missing":
        raise ValueError("ยังไม่ปิดรับงาน ให้คะแนนโดยไม่มีไฟล์ได้เมื่อครูตรวจที่เครื่องแล้ว")
    old = work.score
    if old is not None and old != score:
        _need_reason(reason, "แก้คะแนนเดิม")
    elif old is None and not has_file:
        _need_reason(reason, "ไม่มีไฟล์งานในระบบ")
    elif old is None and score == 0:
        _need_reason(reason, "ให้ 0 คะแนน")
    if send_back and not has_file:
        raise ValueError("ส่งคืนให้แก้ได้เมื่อมีไฟล์ฉบับแรก")
    now = timezone.now()
    if old != score:
        ScoreLog.objects.create(student=work.student, item=f"ใบงานหน่วยที่ {work.lesson.lesson_no}",
                                old="" if old is None else str(old), new=str(score),
                                reason=reason.strip() or "ตรวจครั้งแรก", by=by)
    work.score, work.feedback, work.criteria_met = score, feedback, criteria_met
    work.machine_checked = machine
    work.graded_at, work.graded_by = now, by
    if send_back and not work.returned_at:
        work.returned_at = now
    work.save()


@transaction.atomic
def grade_skill(work, item, scores, by, feedback="", reason="", machine=False):
    if len(scores) != 5 or any(s is None or not 0 <= s <= 4 for s in scores):
        raise ValueError("ให้คะแนนครบทั้ง 5 ด้าน ด้านละ 0 ถึง 4")
    has_file = bool(work.first_file)
    if not has_file and not machine and work.score is None:
        still_open = (not skill_closed(work)) if work.started_at else item.is_open
        if still_open:
            raise ValueError("ยังไม่หมดเวลาประเมิน ให้คะแนนโดยไม่มีไฟล์ได้เมื่อครูตรวจที่เครื่องแล้ว")
    old = [getattr(work, key) for key, _ in Work.SKILLS] if work.score is not None else None
    if old and old != list(scores):
        _need_reason(reason, "แก้คะแนนเดิม")
    elif not old and (0 in scores or not has_file):
        _need_reason(reason, "มีด้านที่ได้ 0 หรือไม่มีไฟล์งาน")
    if old != list(scores):
        def text(values):
            return f"{sum(values)} ({'+'.join(map(str, values))})"
        ScoreLog.objects.create(student=work.student, item="ประเมินทักษะ", old=text(old) if old else "",
                                new=text(scores), reason=reason.strip() or "ตรวจครั้งแรก", by=by)
    for (key, _), value in zip(Work.SKILLS, scores):
        setattr(work, key, value)
    work.score = sum(scores)
    work.feedback, work.machine_checked = feedback, machine
    work.graded_at, work.graded_by = timezone.now(), by
    work.save()
