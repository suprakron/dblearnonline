import json
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import ContactForm
from ..models import (LearningProgress, Lesson, LessonFile, LessonPage, PageProgress, Question, QuizAttempt, Role,
                      SkillTask, StudyDay, Submission, Work)
from ..services import access, chatbot, content, exams, retention, works
from .common import attempt_action, exam_url, learning, role_required

student_only = role_required(Role.STUDENT)


def body_json(request):
    try:
        data = json.loads(request.body or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


@student_only
def consent(request):
    if request.method == "POST" and not request.student.consent_at:
        if request.POST.get("agree"):
            request.student.consent_at = timezone.now()
            request.student.save(update_fields=["consent_at"])
            return redirect("learn")
        messages.error(request, "ทำเครื่องหมายว่าอ่านคำชี้แจงแล้วก่อนเริ่มเรียน")
    return render(request, "dblearn/student/consent.html")


@student_only
def learn(request):
    if not request.student.consent_at:
        return redirect("consent")
    steps = access.learning_path(request.student)
    exam = access.active_exam(request.student)
    current = next((s for s in steps if not s["done"]), None)
    return render(request, "dblearn/student/learn.html", {
        "steps": steps, "current": current, "done_count": sum(s["done"] for s in steps),
        "percent": round(sum(100 if s["done"] else s.get("percent", 0) for s in steps) / len(steps)),
        "exam_url": exam_url(exam) if exam else ""})


def open_unit(request, no):
    lesson = get_object_or_404(Lesson, lesson_no=no, published=True)
    step = access.find_step(request.student, "unit", lesson)
    if not step or step["state"] not in ("open", "done"):
        messages.info(request, f"หน่วยที่ {no} ยังไม่เปิด: {step['why'] if step else ''}")
        return lesson, None
    return lesson, step


@learning
def unit(request, no):
    lesson, step = open_unit(request, no)
    if not step:
        return redirect("learn")
    first_undone = next((i for i, p in enumerate(step["pages"]) if p.pk not in step["page_ids"]), len(step["pages"]))
    pages = [{"page": p, "n": i + 1, "done": p.pk in step["page_ids"], "open": i <= first_undone}
             for i, p in enumerate(step["pages"])]
    resume = 1
    if step["progress"] and step["progress"].last_page_id:
        resume = next((p["n"] for p in pages if p["page"].pk == step["progress"].last_page_id), 1)
    return render(request, "dblearn/student/unit.html", {
        "lesson": lesson, "step": step, "pages": pages, "resume": resume,
        "sheet": works.worksheet_state(step["work"], step["item"])})


@learning
def page(request, no, n):
    lesson, step = open_unit(request, no)
    if not step:
        return redirect("learn")
    pages, student = step["pages"], request.student
    if not 1 <= n <= len(pages):
        raise Http404
    if any(p.pk not in step["page_ids"] for p in pages[:n - 1]):
        messages.info(request, "เรียนหน้าก่อนหน้าให้เสร็จก่อน")
        return redirect("unit", no)
    current = pages[n - 1]
    record, _ = PageProgress.objects.get_or_create(student=student, page=current)
    if request.method == "POST":
        if current.is_activity and not record.done_at:
            messages.info(request, "ทำกิจกรรมนี้ให้ถูกก่อนไปหน้าถัดไป")
            return redirect("page", no, n)
        if not record.done_at:
            record.done_at = timezone.now()
            record.save(update_fields=["done_at"])
        return redirect("page", no, n + 1) if n < len(pages) else redirect("unit", no)
    LearningProgress.objects.update_or_create(student=student, lesson=lesson, defaults={"last_page": current})
    context = {"lesson": lesson, "page": current, "n": n, "total": len(pages), "record": record,
               "percent": step["percent"], "pages": [
                   {"page": p, "n": i + 1, "done": p.pk in step["page_ids"],
                    "open": all(q.pk in step["page_ids"] for q in pages[:i])} for i, p in enumerate(pages)]}
    context.update(page_context(current, student.pk))
    return render(request, "dblearn/student/page.html", context)


def page_context(page, seed):
    context = {"html": content.render_md(page.body) if page.kind != "slides" else "",
               "slides": content.slides(page.body) if page.kind == "slides" else [],
               "youtube": content.youtube_id(page.video_url)}
    if page.is_activity:
        try:
            context["activity"] = content.present_activity(page, seed)
        except ValueError as error:
            context["activity_error"] = str(error)
    return context


@learning
@require_POST
def check(request, pk):
    """ตรวจกิจกรรม: ผิดครั้งแรกให้คำใบ้และหน้าทบทวน ผิดซ้ำเพิ่มคำอธิบายเหตุผล"""
    current = get_object_or_404(LessonPage.objects.select_related("lesson", "review_page"), pk=pk)
    record = get_object_or_404(PageProgress, student=request.student, page=current)
    answer = body_json(request).get("answer")
    if not current.is_activity or not isinstance(answer, dict) or len(answer) > 60:
        return JsonResponse({"error": "คำตอบไม่ถูกต้อง"}, status=400)
    ok, wrong = content.check_activity(current, answer)
    record.last_answer = answer
    if current.kind != "practice" and not record.done_at:
        record.tries += 1
        if record.first_correct is None:
            record.first_correct = ok
    if ok and not record.done_at:
        record.done_at = timezone.now()
    record.save()
    result = {"ok": ok, "wrong": wrong, "tries": record.tries}
    if ok:
        result["explanation"] = content.render_md(current.explanation)
    elif current.kind != "practice":
        result["hint"] = content.render_md(current.hint or "ลองอ่านโจทย์อีกครั้ง แล้วเทียบกับเนื้อหาในหน้าก่อนหน้า")
        if record.tries > 1:
            result["explanation"] = content.render_md(current.explanation)
        if current.review_page:
            order = list(current.lesson.pages.values_list("pk", flat=True)).index(current.review_page_id) + 1
            result["review"] = {"title": current.review_page.title,
                                "url": reverse("page", args=[current.lesson.lesson_no, order])}
    return JsonResponse(result)


@student_only
@require_POST
def beat(request):
    """นับเวลาเรียนทุก 30 วินาทีเมื่อหน้าบทเรียนแสดงอยู่ เปิดหลายแท็บไม่นับซ้ำ"""
    now = timezone.now()
    day, created = StudyDay.objects.get_or_create(student=request.student, date=timezone.localdate())
    elapsed = 0 if created else (now - day.last_seen).total_seconds()
    add = round(elapsed) if elapsed <= 45 else 0
    StudyDay.objects.filter(pk=day.pk).update(last_seen=now, seconds=F("seconds") + add)
    LearningProgress.objects.filter(student=request.student, lesson__lesson_no=body_json(request).get("unit") or 0
                                    ).update(seconds=F("seconds") + add)
    return JsonResponse({"ok": True})


# ---------- สอบ ----------

def exam_step(request, phase, no):
    if phase == "unit":
        lesson, step = open_unit(request, no)
        return (lesson.unit_quiz, step) if step else (None, None)
    step = access.find_step(request.student, phase)
    return exams.main_quiz(), step if step and step["state"] in ("open", "done") else None


@student_only
def exam(request, phase, no=None):
    """หน้าเริ่มสอบ"""
    student = request.student
    if not student.consent_at:
        return redirect("consent")
    active = access.active_exam(student)
    if active:
        return redirect(exam_url(active))
    quiz, step = exam_step(request, phase, no)
    if not step or not quiz:
        messages.info(request, "ยังไม่เปิดให้สอบ")
        return redirect("learn")
    attempt = QuizAttempt.objects.filter(student=student, quiz=quiz, phase=phase).first()
    if attempt:
        return redirect("attempt", attempt.pk)
    if phase == "unit" and step["pages_done"] < len(step["pages"]):
        messages.info(request, "เรียนทุกหน้าในหน่วยให้ครบก่อนทำแบบทดสอบ")
        return redirect("unit", no)
    if not step["item"].is_open or not quiz.approved_at:
        messages.info(request, "ครูยังไม่เปิดแบบทดสอบนี้")
        return redirect("learn")
    if request.method == "POST":
        return redirect("attempt", exams.start(student, quiz, phase).pk)
    return render(request, "dblearn/student/exam_intro.html", {
        "quiz": quiz, "phase": phase, "count": quiz.questions.count(),
        "title": step["title"] if phase != "unit" else quiz.quiz_title, "lesson": step["lesson"]})


@student_only
def attempt(request, pk):
    record = get_object_or_404(QuizAttempt.objects.select_related("quiz__lesson"), pk=pk, student=request.student)
    exams.close_expired(QuizAttempt.objects.filter(pk=pk))
    record.refresh_from_db()
    if record.status != "in_progress":
        return render(request, "dblearn/student/exam_done.html", {"attempt": record, "title": exams.label(record)})
    questions = {q.pk: q for q in record.quiz.questions.prefetch_related("choices")}
    answers = dict(record.answers.values_list("question_id", "choice_id"))
    data = []
    for qid, choice_ids in record.order:
        texts = {c.pk: c.choice_text for c in questions[qid].choices.all()}
        data.append({"id": qid, "text": questions[qid].question_text, "choices": [[c, texts[c]] for c in choice_ids],
                     "image": reverse("question_image", args=[qid]) if questions[qid].question_image else "",
                     "answer": answers.get(qid)})
    return render(request, "dblearn/student/attempt.html", {
        "attempt": record, "title": exams.label(record), "exam_data": {
            "questions": data, "current": record.current,
            "left": max(0, (record.deadline - timezone.now()).total_seconds())}})


@student_only
@require_POST
def save_answers(request, pk):
    record = get_object_or_404(QuizAttempt, pk=pk, student=request.student)
    data = body_json(request)
    answers = data.get("answers")
    try:
        current = min(max(int(data.get("current", 0)), 0), 999)
        pairs = [(int(q), int(c)) for q, c in answers.items()] if isinstance(answers, dict) else []
        for question, choice in pairs or [(None, None)]:
            if not exams.save_answer(record, question, choice, current):
                return JsonResponse({"closed": True})
    except (TypeError, ValueError):
        return JsonResponse({"error": "คำตอบไม่ถูกต้อง"}, status=400)
    return JsonResponse({"saved": [q for q, _ in pairs]})


@student_only
@require_POST
def submit_attempt(request, pk):
    record = get_object_or_404(QuizAttempt, pk=pk, student=request.student)
    exams.close_expired(QuizAttempt.objects.filter(pk=pk))
    exams.finish(record)
    if record.phase == "unit":
        access.unit_state(request.student, record.quiz.lesson)  # บันทึกเวลาจบหน่วยเมื่อครบทุกอย่าง
    return redirect("attempt", pk)


# ---------- งาน ----------

@learning
def worksheet(request, no):
    lesson, step = open_unit(request, no)
    if not step:
        return redirect("learn")
    if request.method == "POST":
        upload = request.FILES.get("file")
        if not upload:
            messages.error(request, "เลือกไฟล์ก่อนส่ง")
        else:
            attempt_action(request, lambda: works.submit_worksheet(request.student, step["item"], upload),
                           lambda s: f"รับไฟล์แล้ว เมื่อ {timezone.localtime(s.submitted_at):%H:%M:%S} น."
                           + (" (ส่งช้า)" if s.is_late else ""))
        return redirect("worksheet", no)
    return render(request, "dblearn/student/worksheet.html", {
        "lesson": lesson, "work": step["work"], "item": step["item"], "html": content.render_md(lesson.worksheet_body),
        "state": works.worksheet_state(step["work"], step["item"]), "ext": ",".join(lesson.extensions)})


@student_only
def skill(request):
    student = request.student
    active = access.active_exam(student)
    if active and hasattr(active, "phase"):
        return redirect(exam_url(active))
    step = access.find_step(student, "skill")
    if not step or not (step["state"] in ("open", "done") or step["started"]):
        messages.info(request, "ยังไม่เปิดประเมินทักษะ")
        return redirect("learn")
    work = step["work"]
    if request.method == "POST":
        if request.POST.get("what") == "start":
            if step["item"].is_open and step["state"] == "open":
                works.start_skill(student)
        elif request.FILES.get("file") and work:
            attempt_action(request, lambda: works.submit_skill(work, request.FILES["file"]),
                           lambda s: f"รับไฟล์แล้ว เมื่อ {timezone.localtime(s.submitted_at):%H:%M:%S} น.")
        else:
            messages.error(request, "เลือกไฟล์ก่อนส่ง")
        return redirect("skill")
    task = SkillTask.objects.first()
    can_send = works.skill_can_send(work)
    until = (work.resend_until if work.resend_until and work.resend_until > timezone.now() else work.deadline
             ) if can_send else None
    return render(request, "dblearn/student/skill.html", {
        "task": task, "work": work, "can_send": can_send, "until": until, "step": step,
        "left": max(0, (until - timezone.now()).total_seconds()) if until else 0,
        "html": content.render_md(task.body) if task and work and work.started_at else "", "skills": Work.SKILLS})


@student_only
def results(request):
    rows = []
    for step in access.learning_path(request.student):
        shown = bool(step["item"].released_at)
        row = {"step": step, "shown": shown, "parts": []}
        work, record = step.get("work"), step.get("attempt")
        if record:
            row["parts"].append(("แบบทดสอบ", record.score if shown else None, record.full_score))
        if step["kind"] == "unit":
            if work:
                row["parts"].append(("ใบงาน", work.score if shown else None, work.full_score))
        elif work and shown and work.score is not None:
            row["skills"] = [(label, getattr(work, key)) for key, label in Work.SKILLS]
            row["parts"].append(("ทักษะรวม", work.score, 20))
            row["passed"] = work.score >= Work.SKILL_PASS
        elif work and step["done"]:
            row["parts"].append(("ทักษะรวม", None, 20))
        row["work"] = work
        rows.append(row)
    return render(request, "dblearn/student/results.html", {"rows": rows})


# ---------- แชทบอทและครู ----------

def _message(m):
    return {"me": m.from_student, "text": m.text,
            "refs": [{"title": r["title"], "url": reverse("page_by_id", args=[r["page"]])} for r in m.refs]}


@student_only
def chat(request):
    student = request.student
    state = access.chat_state(student)
    if request.method == "GET":
        if not state["on"]:
            return JsonResponse({"error": state["why"]}, status=403)
        recent = student.chat_messages.filter(created_at__gte=retention.chat_cutoff()).order_by("-id")[:60]
        return JsonResponse({"messages": [_message(m) for m in reversed(recent)]})
    if not state["on"]:
        return JsonResponse({"error": state["why"]}, status=403)
    data = body_json(request)
    units = Lesson.objects.filter(published=True)
    # ถามจากหน้าอื่นให้นับเป็นของหน่วยที่ยังเรียนไม่จบ
    done = student.progress.exclude(completed_at=None).values("lesson")
    lesson = (units.filter(lesson_no=data.get("unit") or 0).first() or units.exclude(pk__in=done).first()
              or units.last())
    try:
        answer, cleaned = chatbot.ask(student, str(data.get("text", "")), lesson)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse({"message": _message(answer), "cleaned": cleaned})


@learning
def page_by_id(request, pk):
    target = get_object_or_404(LessonPage.objects.select_related("lesson"), pk=pk)
    n = list(target.lesson.pages.values_list("pk", flat=True)).index(target.pk) + 1
    return redirect("page", target.lesson.lesson_no, n)


@student_only
def contact(request):
    """ส่งคำถามถึงครู: กรอก → ตรวจข้อความ → ส่ง ระหว่างสอบแจ้งได้เฉพาะปัญหาทางเทคนิค"""
    technical = bool(access.active_exam(request.student))
    form = ContactForm(request.POST or None)
    form.fields["lesson"].queryset = Lesson.objects.filter(published=True)
    form.fields["lesson"].empty_label = "เลือกหน่วย"
    if technical:
        del form.fields["lesson"]
    else:
        form.fields["lesson"].required = True
    preview = None
    if request.method == "POST" and form.is_valid():
        if request.POST.get("what") == "send":
            recent = request.student.teacher_questions.filter(created_at__gte=timezone.now() - timedelta(hours=1))
            if recent.count() >= 10:
                messages.error(request, "ส่งคำถามครบ 10 ครั้งในชั่วโมงนี้แล้ว")
                return redirect("contact")
            question = form.save(commit=False)
            question.student, question.technical = request.student, technical
            question.save()
            messages.success(request, "ส่งถึงครูประจำห้องแล้ว คำตอบจะแสดงในหน้านี้")
            return redirect("contact")
        if request.POST.get("what") == "preview":
            preview = form.cleaned_data
    questions = list(request.student.teacher_questions.filter(created_at__gte=retention.chat_cutoff()))
    request.student.teacher_questions.exclude(replied_at=None).update(seen=True)
    return render(request, "dblearn/student/contact.html", {
        "form": form, "preview": preview, "technical": technical, "questions": questions})


# ---------- ไฟล์ (ตรวจสิทธิ์ทุกครั้ง) ----------

def _send(field, name=None, download=False):
    try:
        return FileResponse(field.open("rb"), as_attachment=download, filename=name)
    except FileNotFoundError:
        raise Http404("ไม่พบไฟล์")


def submission_file(request, pk):
    item = get_object_or_404(Submission.objects.select_related("work__student__classroom"), pk=pk)
    owner = item.work.student
    mine = request.role == Role.STUDENT and request.student == owner
    teaches = request.role == Role.TEACHER and owner.classroom.teacher_id == request.user.pk
    if not (mine or teaches):
        raise PermissionDenied
    return _send(item.file, item.original_name, True)


def lesson_file(request, pk):
    item = get_object_or_404(LessonFile, pk=pk)
    if request.role not in (Role.STUDENT, Role.TEACHER):
        raise PermissionDenied
    if request.student and access.active_exam(request.student):
        raise PermissionDenied
    return _send(item.file, item.file.name.rsplit("/", 1)[-1], True)


def page_image(request, pk):
    item = get_object_or_404(LessonPage, pk=pk)
    if request.role not in (Role.STUDENT, Role.TEACHER) or not item.image:
        raise PermissionDenied
    return _send(item.image)


def question_image(request, pk):
    item = get_object_or_404(Question, pk=pk)
    taking = request.student and request.student.attempts.filter(quiz=item.quiz, status="in_progress").exists()
    if not item.question_image or not (taking or request.role == Role.TEACHER):
        raise PermissionDenied
    return _send(item.question_image)
