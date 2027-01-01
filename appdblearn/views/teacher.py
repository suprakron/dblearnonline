from datetime import datetime

from django.contrib import messages
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from ..forms import (CourseForm, KnowledgeForm, LessonFileForm, LessonForm, PageForm, QuestionForm, SkillTaskForm)
from ..models import (AccountCode, AccountStatus, Choice, ClassItem, ClassRoom, Course, KnowledgeItem, Lesson,
                      LessonFile, LessonPage, Question, Quiz, QuizAttempt, ResearchGroup, RightsRequest, Role,
                      RosterEntry, SkillTask, StudentProfile, TeacherQuestion, TopicStat, Work)
from ..services import access, accounts, content, exams, exports, reports, retention, works
from .common import attempt_action, form_page, role_required

teacher_only = role_required(Role.TEACHER)


def my_room(request, pk):
    return get_object_or_404(ClassRoom, pk=pk, teacher=request.user)


def my_student(request, pk):
    return get_object_or_404(StudentProfile.objects.select_related("user", "classroom"), pk=pk,
                             classroom__teacher=request.user)


def active_students(room):
    return room.students.filter(user__status=AccountStatus.ACTIVE)


def reason_of(request):
    reason = request.POST.get("reason", "").strip()
    if not reason:
        raise ValueError("ระบุเหตุผลก่อนบันทึก")
    return reason[:500]


@teacher_only
def home(request):
    rooms = []
    for room in request.user.classrooms.all():
        waiting = Work.objects.filter(student__classroom=room, score=None, submissions__isnull=False).distinct()
        rooms.append({"room": room, "students": active_students(room).count(),
                      "pending": room.students.filter(user__status=AccountStatus.PENDING).count(),
                      "to_grade": waiting.count(), "items": access.class_items(room)})
    drafts = Quiz.objects.filter(approved_at=None)
    return render(request, "dblearn/teacher/home.html", {
        "rooms": rooms, "drafts": drafts,
        "questions": TeacherQuestion.objects.filter(student__classroom__teacher=request.user, replied_at=None)[:5]})


# ---------- ห้องเรียน ----------

@teacher_only
def room(request, pk):
    """เปิดหน่วยและการสอบ กำหนดส่ง อนุมัติคะแนน"""
    classroom = my_room(request, pk)
    items = access.class_items(classroom)
    if request.method == "POST":
        item = get_object_or_404(ClassItem, pk=request.POST.get("item"), classroom=classroom)
        what = request.POST.get("what")
        if what == "toggle":
            quiz = item.lesson.unit_quiz if item.lesson else exams.main_quiz()
            if not item.is_open and item.kind != "skill" and not (quiz and quiz.approved_at):
                messages.error(request, f"ยืนยันชุดข้อสอบ “{quiz}” ก่อนเปิด")
            elif not item.is_open and item.kind == "skill" and not SkillTask.objects.exists():
                messages.error(request, "ยังไม่มีโจทย์ประเมินทักษะ")
            else:
                item.is_open = not item.is_open
                item.save(update_fields=["is_open"])
                messages.success(request, f"{'เปิด' if item.is_open else 'ปิด'} {item} แล้ว")
        elif what == "due" and item.kind == "unit":
            value = request.POST.get("due", "")
            due = None
            if value:
                try:
                    due = parse_datetime(value)
                except ValueError:
                    due = None
                if not isinstance(due, datetime):
                    messages.error(request, "วันเวลาไม่ถูกต้อง")
                    return redirect("t_room", pk)
                due = timezone.make_aware(due) if timezone.is_naive(due) else due
            item.due_at = due
            item.save(update_fields=["due_at"])
            messages.success(request, "บันทึกกำหนดส่งแล้ว" if due else "ล้างกำหนดส่งแล้ว")
        elif what == "release":
            item.released_at = None if item.released_at else timezone.now()
            item.released_by = request.user
            item.save(update_fields=["released_at", "released_by"])
            messages.success(request, f"{'แสดง' if item.released_at else 'ซ่อน'}คะแนน {item} แล้ว")
        return redirect("t_room", pk)
    return render(request, "dblearn/teacher/room.html", {"room": classroom, "items": items, "tab": "open"})


@teacher_only
def students(request, pk):
    classroom = my_room(request, pk)
    waiting = [{"student": s, "problems": accounts.roster_check(s)}
               for s in classroom.students.select_related("user").filter(
                   user__status__in=[AccountStatus.PENDING, AccountStatus.RETURNED])]
    codes = set(classroom.students.values_list("student_code", flat=True))
    return render(request, "dblearn/teacher/students.html", {
        "room": classroom, "tab": "students", "waiting": waiting,
        "students": active_students(classroom).select_related("user"),
        "no_account": [r for r in classroom.roster.all() if r.student_code not in codes],
        "codes": request.session.pop(f"codes-{pk}", None)})


@teacher_only
@require_POST
def roster_import(request, pk):
    classroom = my_room(request, pk)
    upload = request.FILES.get("file")
    if not upload:
        messages.error(request, "เลือกไฟล์รายชื่อก่อน")
    else:
        attempt_action(request, lambda: accounts.import_roster(classroom, upload),
                       lambda r: f"นำเข้ารายชื่อใหม่ {r[0]} คน ปรับปรุง {r[1]} คน")
    return redirect("t_students", pk)


@teacher_only
def roster_template(request):
    body = [["69201010001", "นาย", "สมชาย", "ใจดี", "กลุ่มทดลอง"]]
    return exports.to_xlsx([("รายชื่อ", ["รหัสนักเรียน", "คำนำหน้า", "ชื่อ", "นามสกุล", "กลุ่มวิจัย"], body)],
                           "roster-template")


@teacher_only
@require_POST
def roster_delete(request, pk):
    entry = get_object_or_404(RosterEntry, pk=pk, classroom__teacher=request.user)
    entry.delete()
    messages.success(request, "ลบออกจากรายชื่อแล้ว")
    return redirect("t_students", entry.classroom_id)


@teacher_only
@require_POST
def roster_accounts(request, pk):
    """สร้างบัญชีจากรายชื่อ รหัสเปิดใช้แสดงครั้งเดียวในหน้าถัดไป"""
    classroom = my_room(request, pk)
    made = accounts.create_from_roster(classroom, request.user)
    request.session[f"codes-{pk}"] = [[e.student_code, f"{e.prefix}{e.first_name} {e.last_name}", code]
                                      for e, code in made]
    if not made:
        messages.info(request, "ทุกคนในรายชื่อมีบัญชีแล้ว")
    return redirect("t_students", pk)


@teacher_only
@require_POST
def review(request, pk):
    """อนุมัติหรือส่งกลับบัญชีที่สมัครเข้ามา"""
    student = my_student(request, pk)
    if student.user.status not in (AccountStatus.PENDING, AccountStatus.RETURNED):
        raise Http404
    if request.POST.get("what") == "approve":
        accounts.approve(student)
        messages.success(request, f"อนุมัติ {student} แล้ว")
    else:
        def send_back():
            student.user.review_note, student.user.status = reason_of(request), AccountStatus.RETURNED
            student.user.save(update_fields=["review_note", "status"])
        attempt_action(request, send_back, "ส่งกลับให้นักเรียนแก้ไขแล้ว")
    return redirect("t_students", student.classroom_id)


@teacher_only
def student(request, pk):
    """ข้อมูลรายคน: คะแนน การสอบ งาน และประวัติการแก้คะแนน"""
    profile = my_student(request, pk)
    if request.method == "POST":
        what = request.POST.get("what")
        quiz = Quiz.objects.filter(pk=request.POST.get("quiz") or 0).first()
        record = profile.attempts.filter(pk=request.POST.get("attempt") or 0).first()
        if what == "group" and request.POST.get("group") in ResearchGroup.values:
            profile.research_group = request.POST["group"]
            profile.save(update_fields=["research_group"])
            messages.success(request, "บันทึกกลุ่มวิจัยแล้ว")
        elif what == "extend" and record:
            attempt_action(request, lambda: exams.extend(
                record, _minutes(request), reason_of(request), request.user), "เพิ่มเวลาแล้ว")
        elif what == "absent" and quiz:
            phase = request.POST.get("phase")
            if (quiz.lesson_id and phase == "unit") or (not quiz.lesson_id and phase in ("pretest", "posttest")):
                attempt_action(request, lambda: exams.confirm_absent(
                    profile, quiz, phase, reason_of(request), request.user), "ยืนยัน 0 คะแนนแล้ว")
        elif what == "undo" and record:
            attempt_action(request, lambda: exams.undo_absent(record, reason_of(request), request.user),
                           "เปิดให้เข้าสอบแล้ว")
        elif what == "recover":
            def ask():
                AccountCode.objects.filter(user=profile.user, code_hash="", used_at=None).delete()
                AccountCode.objects.create(user=profile.user, purpose="recover", requested_by=request.user,
                                           note=reason_of(request)[:300])
            attempt_action(request, ask, "ส่งคำขอให้ผู้ดูแลระบบออกรหัสกู้บัญชีแล้ว")
        return redirect("t_student", pk)
    exams.close_expired(profile.attempts)
    attempts = {(a.phase, a.quiz_id): a for a in profile.attempts.select_related("quiz__lesson")}
    main = exams.main_quiz()
    rows = [{"title": "สอบก่อนเรียน", "phase": "pretest", "quiz": main}]
    lessons = list(Lesson.objects.filter(published=True))
    rows += [{"title": f"แบบทดสอบหน่วยที่ {l.lesson_no}", "phase": "unit", "quiz": l.unit_quiz} for l in lessons]
    rows += [{"title": "สอบหลังเรียน", "phase": "posttest", "quiz": main}]
    for row in rows:
        row["attempt"] = attempts.get((row["phase"], row["quiz"].pk)) if row["quiz"] else None
    return render(request, "dblearn/teacher/student.html", {
        "profile": profile, "room": profile.classroom, "row": reports.student_rows(
            StudentProfile.objects.filter(pk=pk))[0], "exams": rows, "work_cells": work_cells(profile, lessons),
        "groups": ResearchGroup.choices, "logs": profile.score_logs.select_related("by")})


def _minutes(request):
    try:
        value = int(request.POST.get("minutes", ""))
    except ValueError:
        value = 0
    if not 1 <= value <= 180:
        raise ValueError("ใส่เวลา 1 ถึง 180 นาที")
    return value


# ---------- ตรวจงาน ----------

def work_cells(profile, lessons, items=None):
    items = items or access.class_items(profile.classroom)
    by_lesson = {i.lesson_id: i for i in items if i.kind == "unit"}
    have = {w.lesson_id: w for w in profile.works.all()}
    cells = []
    for lesson in lessons:
        state = works.worksheet_state(have.get(lesson.pk), by_lesson[lesson.pk])
        cells.append({"no": lesson.lesson_no, "title": f"ใบงานหน่วยที่ {lesson.lesson_no}", "state": state,
                      "work": have.get(lesson.pk), "full": lesson.worksheet_score})
    skill = have.get(None)
    if skill and skill.score is not None:
        code, label = "graded", "ตรวจแล้ว"
    elif skill and skill.submissions.all():
        code, label = "sent", "ส่งแล้ว รอตรวจ"
    elif skill and works.skill_closed(skill):
        code, label = "review", "รอครูตรวจสอบ"
    elif skill and skill.started_at:
        code, label = "doing", "กำลังทำ"
    else:
        code, label = "missing", "ยังไม่ส่ง"
    cells.append({"no": 0, "title": "ประเมินทักษะ", "state": {"code": code, "label": label}, "work": skill, "full": 20})
    return cells


@teacher_only
def grading(request, pk):
    classroom = my_room(request, pk)
    lessons = list(Lesson.objects.filter(published=True))
    items = access.class_items(classroom)
    people = active_students(classroom).select_related("user", "classroom").prefetch_related("works__submissions",
                                                                                            "works__lesson")
    return render(request, "dblearn/teacher/grading.html", {
        "room": classroom, "tab": "grading", "lessons": lessons,
        "rows": [{"student": s, "cells": work_cells(s, lessons, items)} for s in people]})


@teacher_only
def grade(request, pk, no):
    """ให้คะแนนใบงาน (no = หน่วย) หรืองานประเมินทักษะ (no = 0)"""
    profile = my_student(request, pk)
    lesson = get_object_or_404(Lesson, lesson_no=no) if no else None
    work = Work.objects.filter(student=profile, lesson=lesson).prefetch_related("submissions").first()
    item = next((i for i in access.class_items(profile.classroom)
                 if i.lesson_id == (lesson.pk if lesson else None) and i.kind == ("unit" if lesson else "skill")), None)
    if not item:
        raise Http404
    posted = request.POST if request.method == "POST" else None
    if posted is not None:
        def save():
            # สร้างแถวในธุรกรรมเดียวกัน ถ้าบันทึกไม่ผ่านจะไม่เหลือแถวว่าง
            with transaction.atomic():
                record = work or Work.objects.get_or_create(student=profile, lesson=lesson)[0]
                what = posted.get("what")
                if what == "resend":
                    return works.allow_resend(record, _minutes(request), reason_of(request), request.user)
                if what == "revision":
                    record.revision_feedback = posted.get("revision_feedback", "")[:3000]
                    return record.save(update_fields=["revision_feedback"])
                common = {"by": request.user, "feedback": posted.get("feedback", "")[:3000],
                          "reason": posted.get("reason", "")[:500], "machine": bool(posted.get("machine"))}
                try:
                    if lesson:
                        return works.grade_worksheet(
                            record, item, int(posted.get("score", "")), send_back=bool(posted.get("send_back")),
                            criteria_met={"yes": True, "no": False}.get(posted.get("criteria")), **common)
                    scores = [int(posted.get(key, "")) for key, _ in Work.SKILLS]
                except ValueError as error:
                    raise ValueError("กรอกคะแนนเป็นจำนวนเต็มให้ครบ" if "invalid literal" in str(error) else str(error))
                return works.grade_skill(record, item, scores, **common)
        if attempt_action(request, save, "บันทึกแล้ว"):
            if lesson:
                access.unit_state(profile, lesson)
            return redirect("t_grade", pk, no)
    return render(request, "dblearn/teacher/grade.html", {
        "profile": profile, "room": profile.classroom, "lesson": lesson, "work": work, "item": item, "posted": posted,
        "state": works.worksheet_state(work, item) if lesson else None,
        "closed": bool(work and works.skill_closed(work)), "full": lesson.worksheet_score if lesson else 20,
        "rubric": [{"key": key, "label": label, "levels": RUBRIC[key],
                    "value": posted.get(key) if posted else (getattr(work, key) if work else None)}
                   for key, label in Work.SKILLS],
        "score": posted.get("score") if posted else (work.score if work else None)})


RUBRIC = {
    "s1": ["ไม่พบหลักฐาน", "มีแบบโครงสร้าง แต่ไม่สอดคล้องกับโจทย์หรือไม่ถูกต้อง", "ออกแบบได้บางส่วน มีข้อผิดพลาดหลายรายการ",
           "โครงสร้างถูกต้องเกือบทั้งหมด มีข้อผิดพลาดเล็กน้อย", "ออกแบบตาราง เขตข้อมูล และโครงสร้างครบถ้วน ถูกต้องตามโจทย์"],
    "s2": ["ไม่พบหลักฐาน", "มีฐานข้อมูลและตาราง แต่สร้างไม่ถูกต้อง", "สร้างได้บางส่วน ยังไม่ครบหรือมีข้อผิดพลาด",
           "สร้างฐานข้อมูลและตารางถูกต้องเกือบทั้งหมด ผิดเล็กน้อย", "สร้างฐานข้อมูล ตาราง เขตข้อมูล และชนิดข้อมูลได้ถูกต้องครบถ้วน"],
    "s3": ["ไม่พบหลักฐาน", "มีการกำหนดคีย์ แต่กำหนดไม่ถูกต้อง", "กำหนดคีย์ได้บางส่วน แต่ยังอ้างอิงข้อมูลผิด",
           "กำหนดคีย์ได้ถูกต้องเกือบทั้งหมด ผิดเล็กน้อย", "กำหนดคีย์ทั้งสองชนิดครบถ้วนและเหมาะกับโครงสร้าง"],
    "s4": ["ไม่พบหลักฐาน", "สร้างความสัมพันธ์แล้ว แต่เชื่อมโยงไม่ถูกต้อง", "เชื่อมโยงได้บางส่วน ยังมีข้อผิดพลาด",
           "เชื่อมโยงถูกต้องเกือบทั้งหมด ผิดเล็กน้อย", "เชื่อมโยงตารางครบถ้วนและถูกต้องตามแบบ"],
    "s5": ["ไม่พบหลักฐาน", "มีการจัดการข้อมูล แต่ไม่ตรงตามเงื่อนไข", "ทำได้บางส่วน มีข้อผิดพลาดที่กระทบความถูกต้องของข้อมูล",
           "จัดการข้อมูลได้ถูกต้องเกือบทั้งหมด ผิดเล็กน้อย", "เพิ่ม แก้ไข และตรวจสอบข้อมูลครบถ้วนถูกต้องตามเงื่อนไข"],
}


# ---------- รายงาน ----------

def topic_table(stats):
    return list(stats.values("topic").annotate(total=Sum("count")).order_by("-total"))


@teacher_only
def report(request, pk):
    classroom = my_room(request, pk)
    rows = reports.student_rows(active_students(classroom))
    fmt = request.GET.get("format")
    if fmt in ("xlsx", "csv", "pdf"):
        head, body = reports.score_table(rows)
        sheets = [("คะแนนรายคน", head, body)]
        if fmt != "csv":
            sheets.append(("สรุปรายห้อง", *summary_table(rows)))
        return exports.export(fmt, sheets, f"scores-room-{classroom.pk}", f"รายงานผลการเรียน {classroom}")
    topics = topic_table(TopicStat.objects.filter(classroom=classroom))
    return render(request, "dblearn/teacher/report.html", {
        "room": classroom, "tab": "report", "rows": rows, "summary": summary_table(rows)[1],
        "compare": reports.compare(rows), "topics": topics, "top": topics[0]["total"] if topics else 1})


def summary_table(rows):
    def line(label, full, values):
        d = reports.describe(values)
        return [label, full, d["n"], d["mean"], d["sd"],
                None if d["mean"] is None else round(d["mean"] * 100 / full, 2)]

    lessons = [u["lesson"] for u in rows[0]["units"]] if rows else []
    body = [line("สอบก่อนเรียน", 40, [r["pre"] for r in rows])]
    for i, lesson in enumerate(lessons):
        full = lesson.worksheet_score + (lesson.unit_quiz.expected_count if lesson.unit_quiz else 0)
        body.append(line(f"หน่วยที่ {lesson.lesson_no}", full, [r["units"][i]["total"] for r in rows]))
    body.append(line("รวมระหว่างเรียน (E1)", 50, [r["e1"] for r in rows]))
    body.append(line("สอบหลังเรียน", 40, [r["post"] for r in rows]))
    for i, (_, label) in enumerate(Work.SKILLS):
        body.append(line(f"ทักษะ: {label}", 4, [r["skills"][i] for r in rows]))
    body.append(line("ทักษะรวม", 20, [r["skill"] for r in rows]))
    return ["รายการ", "คะแนนเต็ม", "จำนวนคน", "ค่าเฉลี่ย", "S.D.", "ร้อยละ"], body


# ---------- คำถามจากนักเรียน ----------

@teacher_only
def questions(request):
    mine = TeacherQuestion.objects.filter(student__classroom__teacher=request.user,
                                          created_at__gte=retention.chat_cutoff())
    if request.method == "POST":
        question = get_object_or_404(mine, pk=request.POST.get("question"))
        reply = request.POST.get("reply", "").strip()
        if reply:
            question.reply, question.replied_at, question.replied_by = reply[:3000], timezone.now(), request.user
            question.seen = False
            question.save()
            messages.success(request, "ส่งคำตอบแล้ว")
        else:
            messages.error(request, "พิมพ์คำตอบก่อนส่ง")
        return redirect("t_questions")
    return render(request, "dblearn/teacher/questions.html", {
        "questions": mine.select_related("student__user", "student__classroom", "lesson")})


@teacher_only
def requests_page(request):
    if request.method == "POST":
        detail = request.POST.get("detail", "").strip()
        if detail:
            RightsRequest.objects.create(by=request.user, detail=detail[:2000])
            messages.success(request, "ส่งถึงผู้ดูแลระบบแล้ว")
        return redirect("t_requests")
    return render(request, "dblearn/teacher/requests.html", {
        "items": RightsRequest.objects.filter(by=request.user)})


# ---------- จัดการบทเรียน ----------

@teacher_only
def lessons(request):
    return render(request, "dblearn/teacher/lessons.html", {
        "lessons": Lesson.objects.prefetch_related("pages", "files"), "quizzes": Quiz.objects.order_by("lesson_id"),
        "task": SkillTask.objects.first(), "knowledge": KnowledgeItem.objects.count()})


@teacher_only
def course_edit(request):
    form = CourseForm(request.POST or None, instance=Course.objects.first())
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "บันทึกแล้ว")
        return redirect("t_lessons")
    return form_page(request, form, "คำอธิบายรายวิชา", "t_lessons")


@teacher_only
def lesson(request, no):
    unit = get_object_or_404(Lesson, lesson_no=no)
    form = LessonForm(request.POST if request.POST.get("what") == "lesson" else None, instance=unit)
    file_form = LessonFileForm()
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "lesson" and form.is_valid():
            form.save()
            messages.success(request, "บันทึกหน่วยแล้ว")
            return redirect("t_lesson", no)
        if what == "file":
            file_form = LessonFileForm(request.POST, request.FILES, instance=LessonFile(lesson=unit))
            if file_form.is_valid():
                file_form.save()
                messages.success(request, "เพิ่มไฟล์แล้ว")
                return redirect("t_lesson", no)
        if what == "delete_file":
            item = get_object_or_404(LessonFile, pk=request.POST.get("file_id"), lesson=unit)
            item.file.delete(save=False)
            item.delete()
            return redirect("t_lesson", no)
        if what == "move":
            move_page(unit, request.POST.get("page"), -1 if request.POST.get("dir") == "up" else 1)
            return redirect("t_lesson", no)
    return render(request, "dblearn/teacher/lesson.html", {"lesson": unit, "form": form, "file_form": file_form,
                                                           "pages": unit.pages.all()})


@transaction.atomic
def move_page(unit, pk, step):
    pages = list(unit.pages.all())
    at = next((i for i, p in enumerate(pages) if str(p.pk) == str(pk)), None)
    if at is None or not 0 <= at + step < len(pages):
        return
    pages[at], pages[at + step] = pages[at + step], pages[at]
    for i, p in enumerate(pages, 1):
        LessonPage.objects.filter(pk=p.pk).update(order=i)


@teacher_only
def page_edit(request, no, pk=None):
    unit = get_object_or_404(Lesson, lesson_no=no)
    page = get_object_or_404(LessonPage, pk=pk, lesson=unit) if pk else LessonPage(
        lesson=unit, order=(unit.pages.aggregate(m=Max("order"))["m"] or 0) + 1)
    if request.method == "POST" and request.POST.get("what") == "delete" and pk:
        page.delete()
        messages.success(request, "ลบหน้าแล้ว")
        return redirect("t_lesson", no)
    form = PageForm(request.POST or None, request.FILES or None, instance=page, lesson=unit)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "บันทึกหน้าแล้ว")
        return redirect("t_preview", page.pk)
    return render(request, "dblearn/teacher/page_edit.html", {"form": form, "lesson": unit, "page": page})


@teacher_only
def preview(request, pk):
    from .student import page_context
    page = get_object_or_404(LessonPage.objects.select_related("lesson"), pk=pk)
    return render(request, "dblearn/teacher/preview.html", {
        "page": page, "lesson": page.lesson, **page_context(page, 0),
        "hint_html": content.render_md(page.hint), "explanation_html": content.render_md(page.explanation)})


@teacher_only
def skill_task(request):
    task = SkillTask.objects.first() or SkillTask()
    form = SkillTaskForm(request.POST or None, instance=task)
    if Work.objects.filter(lesson=None).exclude(started_at=None).exists():
        messages.info(request, "มีนักเรียนเริ่มประเมินแล้ว การแก้โจทย์ตอนนี้ทำให้แต่ละคนได้โจทย์ไม่เหมือนกัน")
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "บันทึกโจทย์แล้ว")
        return redirect("t_lessons")
    return form_page(request, form, "โจทย์ประเมินทักษะ", "t_lessons", "นักเรียนเห็นโจทย์เมื่อกดเริ่มประเมินเท่านั้น")


@teacher_only
def knowledge(request):
    return render(request, "dblearn/teacher/knowledge.html", {
        "items": KnowledgeItem.objects.select_related("lesson")})


@teacher_only
def knowledge_edit(request, pk=None):
    item = get_object_or_404(KnowledgeItem, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("what") == "delete" and item:
        item.delete()
        return redirect("t_knowledge")
    form = KnowledgeForm(request.POST or None, instance=item)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "บันทึกแล้ว")
        return redirect("t_knowledge")
    return form_page(request, form, "คลังความรู้ของ DB Buddy", "t_knowledge",
                     "DB Buddy ใช้ข้อความนี้เป็นหลักฐานในการตอบ ห้ามใส่เฉลยข้อสอบหรือคำตอบใบงาน",
                     danger="ลบรายการนี้" if item else "")


# ---------- ข้อสอบ ----------

def quiz_problems(quiz):
    questions = list(quiz.questions.prefetch_related("choices"))
    problems = []
    if len(questions) != quiz.expected_count:
        problems.append(f"มี {len(questions)} ข้อ ต้องมี {quiz.expected_count} ข้อ")
    for q in questions:
        choices = list(q.choices.all())
        if len(choices) != 4 or sum(c.is_correct for c in choices) != 1:
            problems.append(f"ข้อ {q.question_no} ต้องมี 4 ตัวเลือกและถูก 1 ข้อ")
    return problems


def save_question(quiz, question, text, options, correct, image=None):
    question.quiz, question.question_text = quiz, text
    if image:
        question.question_image = image
    question.save()
    question.choices.all().delete()
    Choice.objects.bulk_create(Choice(question=question, choice_text=o, is_correct=i == correct)
                               for i, o in enumerate(options))
    Quiz.objects.filter(pk=quiz.pk).update(approved_at=None, approved_by=None)


@teacher_only
def quiz(request, pk):
    item = get_object_or_404(Quiz, pk=pk)
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "approve":
            problems = quiz_problems(item)
            if problems:
                messages.error(request, "ยังยืนยันไม่ได้: " + ", ".join(problems[:4]))
            else:
                item.approved_at, item.approved_by = timezone.now(), request.user
                item.save(update_fields=["approved_at", "approved_by"])
                messages.success(request, "ยืนยันชุดข้อสอบแล้ว เปิดสอบได้")
        elif item.locked:
            messages.error(request, "มีนักเรียนเริ่มทำแล้ว แก้ข้อสอบไม่ได้")
        elif what == "import" and request.FILES.get("file"):
            attempt_action(request, lambda: import_questions(item, request.FILES["file"]),
                           lambda n: f"นำเข้า {n} ข้อ แทนชุดเดิมแล้ว ตรวจแล้วกดยืนยันชุดข้อสอบ")
        elif what == "delete":
            with transaction.atomic():
                get_object_or_404(Question, pk=request.POST.get("question"), quiz=item).delete()
                for i, q in enumerate(item.questions.all(), 1):
                    Question.objects.filter(pk=q.pk).update(question_no=i)
                Quiz.objects.filter(pk=pk).update(approved_at=None, approved_by=None)
        return redirect("t_quiz", pk)
    return render(request, "dblearn/teacher/quiz.html", {
        "quiz": item, "questions": item.questions.prefetch_related("choices"), "problems": quiz_problems(item)})


@transaction.atomic
def import_questions(quiz, upload):
    """ไฟล์ .xlsx หรือ .csv หัวคอลัมน์: คำถาม, ก, ข, ค, ง, เฉลย แทนที่ทั้งชุด"""
    rows = accounts.read_table(upload)
    head = rows[0] if rows else []
    names = ["คำถาม", "ก", "ข", "ค", "ง", "เฉลย"]
    if any(n not in head for n in names):
        raise ValueError("หัวคอลัมน์ต้องเป็น คำถาม, ก, ข, ค, ง, เฉลย")
    at = [head.index(n) for n in names]
    quiz.questions.all().delete()
    for line, row in enumerate(rows[1:], 2):
        text, *options, answer = [row[i] if i < len(row) else "" for i in at]
        if not text or not all(options) or answer not in names[1:5]:
            raise ValueError(f"แถวที่ {line}: ข้อมูลไม่ครบ หรือเฉลยไม่ใช่ ก ข ค ง")
        save_question(quiz, Question(question_no=line - 1), text, options, names[1:5].index(answer))
    return len(rows) - 1


@teacher_only
def quiz_export(request, pk):
    item = get_object_or_404(Quiz, pk=pk)
    body = []
    for q in item.questions.prefetch_related("choices"):
        choices = list(q.choices.all())
        body.append([q.question_text, *[c.choice_text for c in choices],
                     next(("กขคง"[i] for i, c in enumerate(choices) if c.is_correct), "")])
    return exports.to_xlsx([("ข้อสอบ", ["คำถาม", "ก", "ข", "ค", "ง", "เฉลย"], body)], f"quiz-{pk}")


@teacher_only
def question_edit(request, quiz_pk, pk=None):
    item = get_object_or_404(Quiz, pk=quiz_pk)
    if item.locked:
        messages.error(request, "มีนักเรียนเริ่มทำแล้ว แก้ข้อสอบไม่ได้")
        return redirect("t_quiz", quiz_pk)
    question = get_object_or_404(Question, pk=pk, quiz=item) if pk else Question(
        question_no=item.questions.count() + 1)
    initial = {}
    if pk:
        choices = list(question.choices.all())
        initial = {"question_text": question.question_text,
                   "correct": next((str(i) for i, c in enumerate(choices) if c.is_correct), "0"),
                   **{f"c{i}": c.choice_text for i, c in enumerate(choices[:4])}}
    form = QuestionForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            save_question(item, question, d["question_text"], [d[f"c{i}"] for i in range(4)], int(d["correct"]),
                          d["question_image"])
        messages.success(request, f"บันทึกข้อ {question.question_no} แล้ว")
        return redirect("t_quiz", quiz_pk)
    return form_page(request, form, f"ข้อ {question.question_no} · {item}", "t_lessons",
                     "เมื่อแก้ข้อสอบ ต้องยืนยันชุดข้อสอบอีกครั้งก่อนเปิดสอบ")
