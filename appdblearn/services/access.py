"""เส้นทางเรียน การปลดล็อก และช่วงที่แชทบอทเปิดใช้ได้"""
from django.utils import timezone

from ..models import (ClassItem, LearningProgress, Lesson, PageProgress, QuizAttempt, SystemSetting, Work)
from . import exams, works

Kind = ClassItem.Kind


def class_items(classroom):
    """สวิตช์ทั้งหมดของห้องตามลำดับเส้นทางเรียน สร้างให้อัตโนมัติถ้ายังไม่มี"""
    wanted = [(Kind.PRETEST, None)]
    wanted += [(Kind.UNIT, lesson) for lesson in Lesson.objects.filter(published=True)]
    wanted += [(Kind.POSTTEST, None), (Kind.SKILL, None)]
    have = {(i.kind, i.lesson_id): i for i in classroom.items.select_related("lesson")}
    result = []
    for kind, lesson in wanted:
        item = have.get((kind, lesson.pk if lesson else None))
        if not item:
            item, _ = ClassItem.objects.get_or_create(classroom=classroom, kind=kind, lesson=lesson)
        result.append(item)
    return result


def unit_state(student, lesson):
    """ความครบถ้วนของหน่วย และบันทึกเวลาจบเมื่อครบครั้งแรก"""
    progress = LearningProgress.objects.filter(student=student, lesson=lesson).first()
    pages = list(lesson.pages.all())
    done = set(PageProgress.objects.filter(student=student, page__lesson=lesson).exclude(done_at=None)
               .values_list("page_id", flat=True))
    attempt = QuizAttempt.objects.filter(student=student, quiz__lesson=lesson, phase="unit").first()
    work = Work.objects.filter(student=student, lesson=lesson).prefetch_related("submissions").first()
    pages_done = sum(p.pk in done for p in pages)
    quiz_done = bool(attempt and attempt.status != "in_progress")
    work_done = bool(work and (work.first_file or work.score is not None))
    complete = bool(progress and progress.completed_at)
    if not complete and pages and pages_done == len(pages) and quiz_done and work_done:
        progress, _ = LearningProgress.objects.get_or_create(student=student, lesson=lesson)
        progress.completed_at = timezone.now()
        progress.save(update_fields=["completed_at"])
        complete = True
    total = len(pages) + 2
    return {"progress": progress, "pages": pages, "page_ids": done, "pages_done": pages_done, "attempt": attempt,
            "quiz_done": quiz_done, "work": work, "work_done": work_done, "complete": complete,
            "percent": 100 if complete else round((pages_done + quiz_done + work_done) * 100 / total)}


def learning_path(student):
    """ขั้นตอนทั้งหมด: สอบก่อนเรียน → หน่วย 1 → 2 → 3 → สอบหลังเรียน → ประเมินทักษะ"""
    exams.close_expired(student.attempts)
    attempts = {a.phase: a for a in student.attempts.exclude(phase="unit")}
    steps, previous_done = [], bool(student.consent_at)
    for item in class_items(student.classroom):
        step = {"item": item, "kind": item.kind, "lesson": item.lesson, "title": str(item)}
        if item.kind == Kind.UNIT:
            step.update(unit_state(student, item.lesson))
            started, done = bool(step["progress"]), step["complete"]
        elif item.kind == Kind.SKILL:
            work = Work.objects.filter(student=student, lesson=None).prefetch_related("submissions").first()
            step["work"] = work
            started = bool(work and work.started_at)
            done = bool(work) and (bool(work.first_file) or work.score is not None or works.skill_closed(work))
        else:
            attempt = attempts.get(item.kind)
            step["attempt"] = attempt
            started = bool(attempt)
            done = bool(attempt and attempt.status != "in_progress")
        if done:
            state, why = "done", ""
        elif not previous_done:
            state, why = "locked", "ทำขั้นก่อนหน้าให้เสร็จก่อน"
        elif not item.is_open:
            state, why = "waiting", "รอครูเปิด"
        else:
            state, why = "open", ""
        step.update(state=state, why=why, started=started, done=done)
        steps.append(step)
        previous_done = previous_done and done
    return steps


def find_step(student, kind, lesson=None):
    return next((s for s in learning_path(student)
                 if s["kind"] == kind and (lesson is None or s["lesson"] == lesson)), None)


def active_exam(student):
    """การสอบที่กำลังจับเวลาอยู่ (attempt หรือ work) ระหว่างนี้ปิดบทเรียนและแชทบอท"""
    now = timezone.now()
    attempt = student.attempts.filter(status="in_progress", deadline__gt=now).first()
    if attempt:
        return attempt
    work = Work.objects.filter(student=student, lesson=None, deadline__gt=now, score=None).first()
    if work and not work.submissions.exists():
        return work
    return None


def chat_state(student):
    """แชทบอทเปิดเฉพาะช่วงเรียนและฝึก ตรวจที่เซิร์ฟเวอร์ทุกครั้งที่ส่งข้อความ"""
    def off(reason):
        return {"on": False, "why": reason}

    if not SystemSetting.load().chatbot_enabled:
        return off("ผู้ดูแลระบบปิด DB Buddy ชั่วคราว")
    if not student.consent_at:
        return off("อ่านคำชี้แจงก่อนเริ่มใช้งาน")
    if active_exam(student):
        return off("DB Buddy ปิดระหว่างการสอบ")
    finished = set(student.attempts.exclude(status="in_progress").values_list("phase", flat=True))
    if "pretest" not in finished:
        return off("DB Buddy จะเปิดหลังทำแบบทดสอบก่อนเรียน")
    # ครูเปิดห้องสอบแล้วแต่ยังไม่กดเริ่ม ก็ต้องปิดด้วย เพื่อไม่ให้ถามจากอีกเครื่องหนึ่ง
    open_kinds = set(ClassItem.objects.filter(classroom=student.classroom, is_open=True)
                     .values_list("kind", flat=True))
    if Kind.POSTTEST in open_kinds and "posttest" not in finished:
        return off("DB Buddy ปิดระหว่างการสอบหลังเรียน")
    if Kind.SKILL in open_kinds:
        work = Work.objects.filter(student=student, lesson=None).first()
        if not work or not (work.submissions.exists() or work.score is not None or works.skill_closed(work)):
            return off("DB Buddy ปิดระหว่างการประเมินทักษะ")
    return {"on": True, "why": ""}
