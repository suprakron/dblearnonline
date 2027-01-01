"""การสอบ: สุ่มข้อ จับเวลา บันทึกคำตอบ และตรวจที่เซิร์ฟเวอร์"""
import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from ..models import Choice, Quiz, QuizAttempt, ScoreLog, StudentAnswer

Status = QuizAttempt.Status


def main_quiz():
    return Quiz.objects.filter(lesson=None).first()


def start(student, quiz, phase):
    """เริ่มทำ หรือคืนครั้งเดิมถ้าเคยเริ่มแล้ว (ทำได้ครั้งเดียว)"""
    with transaction.atomic():
        attempt = QuizAttempt.objects.filter(student=student, quiz=quiz, phase=phase).first()
        if attempt:
            return attempt
        order = []
        for question in quiz.questions.prefetch_related("choices"):
            choices = [c.pk for c in question.choices.all()]
            random.shuffle(choices)
            order.append([question.pk, choices])
        random.shuffle(order)
        now = timezone.now()
        attempt, _ = QuizAttempt.objects.get_or_create(
            student=student, quiz=quiz, phase=phase,
            defaults={"order": order, "full_score": len(order), "started_at": now,
                      "deadline": now + timedelta(minutes=quiz.time_limit)})
        return attempt


def finish(attempt, status=Status.SUBMITTED):
    """ปิดการสอบและคิดคะแนน เรียกซ้ำได้โดยผลไม่เปลี่ยน"""
    with transaction.atomic():
        now = timezone.now()
        changed = QuizAttempt.objects.filter(pk=attempt.pk, status=Status.IN_PROGRESS).update(
            status=status, submitted_at=min(now, attempt.deadline))
        if changed:
            score = StudentAnswer.objects.filter(attempt=attempt, choice__is_correct=True).count()
            QuizAttempt.objects.filter(pk=attempt.pk).update(score=score)
    attempt.refresh_from_db()
    return attempt


def close_expired(attempts=None):
    attempts = QuizAttempt.objects.all() if attempts is None else attempts
    for attempt in attempts.filter(status=Status.IN_PROGRESS, deadline__lte=timezone.now()):
        finish(attempt, Status.TIMEOUT)


def save_answer(attempt, question_id, choice_id, current):
    """คืน False เมื่อหมดเวลาหรือส่งไปแล้ว"""
    with transaction.atomic():
        # update ก่อนเพื่อจับจองแถว ป้องกันคำตอบแทรกหลังคิดคะแนน
        alive = QuizAttempt.objects.filter(
            pk=attempt.pk, status=Status.IN_PROGRESS, deadline__gt=timezone.now()).update(current=current)
        if not alive:
            return False
        if question_id is not None:
            if question_id not in {q for q, _ in attempt.order}:
                raise ValueError("ข้อนี้ไม่อยู่ในชุดข้อสอบ")
            choice = Choice.objects.filter(pk=choice_id, question_id=question_id).first()
            if not choice:
                raise ValueError("ไม่พบตัวเลือก")
            StudentAnswer.objects.update_or_create(attempt=attempt, question_id=question_id,
                                                   defaults={"choice": choice})
    return True


def label(attempt):
    if attempt.phase == "unit":
        return f"แบบทดสอบหน่วยที่ {attempt.quiz.lesson.lesson_no}"
    return "แบบทดสอบ" + attempt.get_phase_display()


@transaction.atomic
def extend(attempt, minutes, reason, by):
    """ครูเพิ่มเวลาเมื่อระบบขัดข้อง ถ้าหมดเวลาไปแล้วจะเปิดให้ทำต่อจากเดิม"""
    if attempt.status not in (Status.IN_PROGRESS, Status.TIMEOUT):
        raise ValueError("ส่งข้อสอบแล้ว เพิ่มเวลาไม่ได้")
    old = attempt.deadline
    attempt.deadline = max(timezone.now(), attempt.deadline) + timedelta(minutes=minutes)
    attempt.status = Status.IN_PROGRESS
    attempt.submitted_at = None
    attempt.score = None
    attempt.save()
    ScoreLog.objects.create(student=attempt.student, item=label(attempt), by=by, reason=reason,
                            old=f"หมดเวลา {timezone.localtime(old):%H:%M}",
                            new=f"หมดเวลา {timezone.localtime(attempt.deadline):%H:%M}")


@transaction.atomic
def confirm_absent(student, quiz, phase, reason, by):
    now = timezone.now()
    attempt, created = QuizAttempt.objects.get_or_create(
        student=student, quiz=quiz, phase=phase,
        defaults={"deadline": now, "submitted_at": now, "status": Status.ABSENT, "score": 0,
                  "full_score": quiz.questions.count()})
    if not created:
        raise ValueError("นักเรียนเริ่มทำข้อสอบแล้ว")
    ScoreLog.objects.create(student=student, item=label(attempt), old="ยังไม่เข้าสอบ", new="0", reason=reason, by=by)


@transaction.atomic
def undo_absent(attempt, reason, by):
    if attempt.status != Status.ABSENT:
        raise ValueError("ยกเลิกได้เฉพาะรายการที่ครูยืนยันว่าไม่เข้าสอบ")
    ScoreLog.objects.create(student=attempt.student, item=label(attempt), old="0 (ไม่เข้าสอบ)",
                            new="เปิดให้เข้าสอบ", reason=reason, by=by)
    attempt.delete()
