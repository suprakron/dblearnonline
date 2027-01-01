"""คะแนนรายคน ค่า E1/E2 และการเปรียบเทียบก่อนกับหลังเรียน"""
from decimal import ROUND_HALF_UP, Decimal
from math import sqrt
from statistics import mean, stdev

from django.db.models import Count, Max, Min, Sum

from ..models import (LearningProgress, Lesson, QuizAttempt, StudentProfile, Work)
from . import exams

E1_FULL, E2_FULL, CRITERION = 50, 40, 80


def student_rows(students):
    """หนึ่งแถวต่อคน คะแนนที่ยังไม่มีเป็น None เสมอ ไม่แทนด้วยศูนย์"""
    students = list(students.select_related("user", "classroom"))
    ids = [s.pk for s in students]
    exams.close_expired(QuizAttempt.objects.filter(student__in=ids))
    lessons = list(Lesson.objects.filter(published=True))
    attempts = {}
    for a in QuizAttempt.objects.filter(student__in=ids).exclude(status="in_progress").select_related("quiz"):
        attempts[a.student_id, a.phase, a.quiz.lesson_id] = a
    works = {(w.student_id, w.lesson_id): w for w in Work.objects.filter(student__in=ids)}
    progress = {(p.student_id, p.lesson_id): p for p in LearningProgress.objects.filter(student__in=ids)}
    days = {d["pk"]: d for d in StudentProfile.objects.filter(pk__in=ids).values("pk")
            .annotate(days=Count("study_days"), seconds=Sum("study_days__seconds"),
                      first=Min("study_days__first_seen"), last=Max("study_days__last_seen"))}
    rows = []
    for s in students:
        def quiz_score(phase, lesson_id=None):
            a = attempts.get((s.pk, phase, lesson_id))
            return a.score if a else None

        units, missing = [], []
        for lesson in lessons:
            quiz, work = quiz_score("unit", lesson.pk), works.get((s.pk, lesson.pk))
            sheet = work.score if work else None
            p = progress.get((s.pk, lesson.pk))
            units.append({"lesson": lesson, "quiz": quiz, "sheet": sheet,
                          "total": None if quiz is None or sheet is None else quiz + sheet,
                          "done": bool(p and p.completed_at), "seconds": p.seconds if p else 0,
                          "chats": p.chat_count if p else 0})
            if quiz is None:
                missing.append(f"แบบทดสอบหน่วย {lesson.lesson_no}")
            if sheet is None:
                missing.append(f"ใบงานหน่วย {lesson.lesson_no}")
        pre, post = quiz_score("pretest"), quiz_score("posttest")
        if post is None:
            missing.append("สอบหลังเรียน")
        skill = works.get((s.pk, None))
        skills = [getattr(skill, key) if skill else None for key, _ in Work.SKILLS]
        skill_total = skill.score if skill else None
        study = days.get(s.pk, {})
        rows.append({
            "student": s, "pre": pre, "post": post, "gain": None if None in (pre, post) else post - pre,
            "units": units, "e1": None if any(u["total"] is None for u in units) else sum(u["total"] for u in units),
            "skills": skills, "skill": skill_total,
            "skill_percent": None if skill_total is None else skill_total * 5,
            "passed": None if skill_total is None else skill_total >= Work.SKILL_PASS,
            "missing": missing, "days": study.get("days") or 0, "seconds": study.get("seconds") or 0,
            "last": study.get("last"), "chats": sum(u["chats"] for u in units),
            "progress": round(sum(u["done"] for u in units) * 100 / len(units)) if units else 0,
        })
    return rows


def two_places(value):
    return Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP)


def efficiency(rows):
    """E1/E2 ตามเกณฑ์ 80/80 สรุปเมื่อคะแนนครบทุกคนเท่านั้น"""
    n = len(rows)
    waiting = [r for r in rows if r["missing"]]
    result = {"n": n, "waiting": waiting, "ready": bool(n) and not waiting}
    if result["ready"]:
        e1_sum, e2_sum = sum(r["e1"] for r in rows), sum(r["post"] for r in rows)
        result.update(
            e1_sum=e1_sum, e2_sum=e2_sum, e1_full=n * E1_FULL, e2_full=n * E2_FULL,
            e1=two_places(Decimal(e1_sum * 100) / (n * E1_FULL)),
            e2=two_places(Decimal(e2_sum * 100) / (n * E2_FULL)),
            # เทียบเกณฑ์จากค่าจริงก่อนปัดเศษ
            passed=e1_sum * 100 >= CRITERION * n * E1_FULL and e2_sum * 100 >= CRITERION * n * E2_FULL)
    return result


def describe(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0, "mean": None, "sd": None}
    return {"n": len(values), "mean": round(mean(values), 2),
            "sd": round(stdev(values), 2) if len(values) > 1 else None}


def compare(rows):
    """เทียบก่อนและหลังเรียนของคนเดียวกัน (paired t) ใช้เฉพาะคนที่มีคะแนนทั้งสองครั้ง"""
    pairs = [r for r in rows if r["gain"] is not None]
    gains = [r["gain"] for r in pairs]
    result = {"n": len(pairs), "pre": describe([r["pre"] for r in pairs]),
              "post": describe([r["post"] for r in pairs]), "gain": describe(gains), "t": None, "df": None}
    if len(gains) > 1 and stdev(gains) > 0:
        result["t"] = round(mean(gains) / (stdev(gains) / sqrt(len(gains))), 3)
        result["df"] = len(gains) - 1
    return result


def minutes(seconds):
    return round((seconds or 0) / 60)


def score_table(rows, anonymous=False):
    """หัวตารางและข้อมูลสำหรับส่งออก"""
    lessons = [u["lesson"] for u in rows[0]["units"]] if rows else []
    head = ["รหัสวิจัย", "กลุ่ม"] if anonymous else ["รหัสนักเรียน", "ชื่อ-สกุล", "ห้อง"]
    head += ["ก่อนเรียน (40)"]
    for lesson in lessons:
        n = lesson.lesson_no
        head += [f"ทดสอบหน่วย {n}", f"ใบงานหน่วย {n}", f"รวมหน่วย {n}"]
    head += ["รวม E1 (50)", "หลังเรียน (40)", "ผลต่าง"]
    head += [f"ทักษะ {i}" for i in range(1, 6)] + ["ทักษะรวม (20)", "ร้อยละทักษะ", "ผลทักษะ"]
    head += ["ความก้าวหน้า (%)", "วันที่เข้าเรียน", "เวลาเรียน (นาที)", "ถาม DB Buddy (ครั้ง)", "คะแนนที่ยังขาด"]
    body = []
    for r in rows:
        s = r["student"]
        line = [s.research_code, s.get_research_group_display()] if anonymous else [
            s.student_code, str(s.user), s.classroom.name]
        line += [r["pre"]]
        for u in r["units"]:
            line += [u["quiz"], u["sheet"], u["total"]]
        line += [r["e1"], r["post"], r["gain"], *r["skills"], r["skill"], r["skill_percent"],
                 {True: "ผ่าน", False: "ไม่ผ่าน", None: None}[r["passed"]],
                 r["progress"], r["days"], minutes(r["seconds"]), r["chats"], ", ".join(r["missing"])]
        body.append(line)
    return head, body
