"""ทดสอบตามเงื่อนไขในเอกสารความต้องการ รันด้วย: python manage.py test"""
import csv
import io
import json
import re
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Thread
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from .models import (AccountCode, ChatMessage, ClassItem, ClassRoom, CustomUser, GroupSummary, LearningProgress, Lesson,
                     LessonPage, PageProgress, Question, Quiz, QuizAttempt, Role, RosterEntry, ScoreLog,
                     StudentAnswer, StudentProfile, StudyDay, SystemLog, SystemSetting, TeacherQuestion, TopicStat, Work)
from .services import access, backup, chatbot, content, exams, reports, retention, works

TMP = tempfile.mkdtemp()
PASSWORD = "Access-demo-2569"
ACCDB = b"\x00\x01\x00\x00Standard ACE DB" + b"\x00" * 200


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def upload(name="work.accdb", data=ACCDB):
    return SimpleUploadedFile(name, data)


def xlsx(rows, name="list.xlsx"):
    book, out = Workbook(), io.BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(out)
    return SimpleUploadedFile(name, out.getvalue())


settings_for_test = override_settings(
    MEDIA_ROOT=Path(TMP) / "media", BACKUP_ROOT=Path(TMP) / "backups", OPENAI_API_KEY="",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])


class World:
    """ห้องเรียนตัวอย่างหนึ่งห้อง"""
    @classmethod
    def build(cls):
        call_command("setup_course", stdout=io.StringIO())
        cls.teacher = CustomUser.objects.create_user("kru", "kru@example.com", PASSWORD, first_name="ครู", role=Role.TEACHER)
        cls.admin = CustomUser.objects.create_user("boss", "", PASSWORD, first_name="ผู้ดูแล", role=Role.ADMIN)
        cls.researcher = CustomUser.objects.create_user("wijai", "", PASSWORD, first_name="วิจัย", role=Role.RESEARCHER)
        cls.room = ClassRoom.objects.create(name="ปวช.2/1", teacher=cls.teacher, research_group="experiment")
        cls.student = cls.make_student("69001", "กานดา", "มีสุข")
        access.class_items(cls.room)

    @classmethod
    def make_student(cls, code, first="สมชาย", last="ใจดี", room=None, group="experiment", consent=True):
        user = CustomUser.objects.create_user(code, f"{code}@example.com", PASSWORD, first_name=first, last_name=last)
        return StudentProfile.objects.create(user=user, student_code=code, classroom=room or cls.room,
                                             research_group=group, consent_at=timezone.now() if consent else None)

    def open(self, kind, no=None):
        Quiz.objects.update(approved_at=timezone.now())
        item = ClassItem.objects.get(classroom=self.room, kind=kind, lesson__lesson_no=no) if no else \
            ClassItem.objects.get(classroom=self.room, kind=kind)
        item.is_open = True
        item.save()
        return item

    def login(self, who, role=None):
        client = Client()
        client.force_login(getattr(who, "user", who))
        if role:
            client.post("/role/", {"role": role})
        return client

    def sit(self, student, phase, right, lesson_no=None):
        """ทำข้อสอบให้ถูกตามจำนวนที่กำหนด"""
        quiz = Lesson.objects.get(lesson_no=lesson_no).unit_quiz if lesson_no else exams.main_quiz()
        attempt = exams.start(student, quiz, phase)
        for i, question in enumerate(quiz.questions.prefetch_related("choices")):
            choice = next(c for c in question.choices.all() if c.is_correct == (i < right))
            exams.save_answer(attempt, question.pk, choice.pk, i)
        return exams.finish(attempt)

    def finish_unit(self, student, no, quiz=None, sheet=None):
        lesson = Lesson.objects.get(lesson_no=no)
        self.sit(student, "unit", lesson.unit_quiz.expected_count if quiz is None else quiz, no)
        for page in lesson.pages.all():
            PageProgress.objects.update_or_create(student=student, page=page, defaults={"done_at": timezone.now()})
        Work.objects.update_or_create(student=student, lesson=lesson,
                                      defaults={"score": lesson.worksheet_score if sheet is None else sheet})


@settings_for_test
class BaseTest(World, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()

    def setUp(self):
        cache.clear()


class SeedTest(BaseTest):
    def test_plan_matches_document(self):
        self.assertEqual(list(Lesson.objects.values_list("lesson_no", "study_duration", "worksheet_score")),
                         [(1, 240, 5), (2, 480, 10), (3, 480, 10)])
        for quiz in Quiz.objects.all():
            self.assertIsNone(quiz.approved_at, "ข้อสอบร่างต้องรอครูยืนยัน")
            self.assertEqual(quiz.questions.count(), quiz.expected_count)
            for q in quiz.questions.all():
                self.assertEqual((q.choices.count(), q.choices.filter(is_correct=True).count()), (4, 1), q.question_text)
                self.assertEqual(len(set(q.choices.values_list("choice_text", flat=True))), 4)
        texts = list(Question.objects.values_list("question_text", flat=True))
        self.assertEqual(len(texts), len(set(texts)))
        self.assertEqual(exams.main_quiz().questions.count(), reports.E2_FULL)

    def test_activities_are_valid(self):
        for page in LessonPage.objects.all():
            if page.is_activity:
                content.present_activity(page, 1)
                self.assertTrue(page.review_page_id, page.title)

    def test_run_twice_changes_nothing(self):
        before = LessonPage.objects.count()
        call_command("setup_course", stdout=io.StringIO())
        self.assertEqual(LessonPage.objects.count(), before)


class AccountTest(BaseTest):
    def form(self, **extra):
        return {"prefix": "นาย", "first_name": "ปกรณ์", "last_name": "รุ่งเรือง", "student_code": "69050",
                "classroom": self.room.pk, "email": "p@example.com", "password": PASSWORD, "password2": PASSWORD, **extra}

    def test_register_wait_approve(self):
        RosterEntry.objects.create(classroom=self.room, student_code="69050", first_name="ปกรณ์", last_name="รุ่งเรือง",
                                   research_group="small")
        client = Client()
        self.assertRedirects(client.post("/register/", self.form()), "/pending/")
        for path in ("/learn/", "/learn/unit/1/", "/results/"):
            self.assertRedirects(client.get(path), "/pending/")
        student = StudentProfile.objects.get(student_code="69050")
        teacher = self.login(self.teacher)
        teacher.post(f"/teacher/student/{student.pk}/review/", {"what": "approve"})
        student.refresh_from_db()
        self.assertEqual((student.user.status, student.research_group), ("active", "small"))
        self.assertRedirects(client.get("/learn/"), "/learn/consent/")
        link = re.search(r"http://testserver(\S+)", mail.outbox[0].body).group(1)
        client.get(link)
        student.user.refresh_from_db()
        self.assertTrue(student.user.email_verified)

    def test_return_needs_reason_then_fix(self):
        client = Client()
        client.post("/register/", self.form(student_code="69051"))
        student = StudentProfile.objects.get(student_code="69051")
        teacher, url = self.login(self.teacher), f"/teacher/student/{student.pk}/review/"
        teacher.post(url, {"what": "return"})
        student.user.refresh_from_db()
        self.assertEqual(student.user.status, "pending")
        teacher.post(url, {"what": "return", "reason": "รหัสผิด"})
        self.assertContains(client.get("/pending/"), "รหัสผิด")
        client.post("/pending/", self.form(student_code="69052"))
        student.refresh_from_db()
        self.assertEqual((student.student_code, student.user.status), ("69052", "pending"))

    def test_register_explains_when_no_room(self):
        self.assertContains(Client().get("/register/"), self.room.name)
        StudentProfile.objects.all().delete()
        ClassRoom.objects.all().delete()
        self.assertContains(Client().get("/register/"), "ยังไม่มีห้องเรียน")

    def test_no_duplicate_account(self):
        response = Client().post("/register/", self.form(student_code="69001"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StudentProfile.objects.filter(student_code="69001").count(), 1)

    def test_reset_link_15_minutes_once_and_verified_only(self):
        client = Client()
        client.post("/forgot/", {"email": self.student.user.email})
        self.assertEqual(len(mail.outbox), 0)
        CustomUser.objects.filter(pk=self.student.user_id).update(email_verified=True)
        client.post("/forgot/", {"email": self.student.user.email})
        link = re.search(r"https?://[^/]+(/reset/\S+)", mail.outbox[0].body).group(1)
        from django.contrib.auth.tokens import PasswordResetTokenGenerator
        later = PasswordResetTokenGenerator()._now() + timedelta(minutes=16)
        with mock.patch.object(PasswordResetTokenGenerator, "_now", return_value=later):
            self.assertFalse(Client().get(link, follow=True).context["validlink"])
        page = client.get(link, follow=True)
        self.assertTrue(page.context["validlink"])
        new = "Another-pass-77"
        client.post(page.request["PATH_INFO"], {"new_password1": new, "new_password2": new})
        self.assertTrue(Client().login(username="69001", password=new))
        self.assertFalse(Client().get(link, follow=True).context["validlink"])

    def test_recovery_code_flow(self):
        teacher, admin = self.login(self.teacher), self.login(self.admin)
        teacher.post(f"/teacher/student/{self.student.pk}/", {"what": "recover"})
        self.assertFalse(AccountCode.objects.exists(), "ต้องระบุวิธียืนยันตัวตน")
        teacher.post(f"/teacher/student/{self.student.pk}/", {"what": "recover", "reason": "พบตัวและตรวจบัตร"})
        code = AccountCode.objects.get()
        plain = admin.post("/system/codes/", {"code": code.pk}).context["shown"]["code"]
        code.refresh_from_db()
        self.assertNotIn(plain, code.code_hash)
        client = Client()
        bad = client.post("/redeem/", {"student_code": "69001", "code": "AAAA-AAAA-AAAA"})
        self.assertEqual(bad.status_code, 200)
        self.assertRedirects(client.post("/redeem/", {"student_code": "69001", "code": plain}), "/redeem/password/")
        client.post("/redeem/password/", {"new_password1": "Fresh-pass-88", "new_password2": "Fresh-pass-88"})
        self.assertTrue(Client().login(username="69001", password="Fresh-pass-88"))
        self.assertEqual(Client().post("/redeem/", {"student_code": "69001", "code": plain}).status_code, 200)

    def test_roster_import_and_accounts(self):
        teacher = self.login(self.teacher)
        head = ["รหัสนักเรียน", "คำนำหน้า", "ชื่อ", "นามสกุล", "กลุ่มวิจัย"]
        teacher.post(f"/teacher/room/{self.room.pk}/roster/", {"file": xlsx([head, [69100, "นาย", "ก้อง", "ดีใจ", ""], [69101, "นาย", "", "x", ""]])})
        self.assertFalse(RosterEntry.objects.exists(), "แถวผิดต้องไม่นำเข้าบางส่วน")
        teacher.post(f"/teacher/room/{self.room.pk}/roster/", {"file": xlsx([head, [69100, "นาย", "ก้อง", "ดีใจ", ""]])})
        self.assertEqual(RosterEntry.objects.get().research_group, "experiment")
        teacher.post(f"/teacher/room/{self.room.pk}/accounts/")
        page = teacher.get(f"/teacher/room/{self.room.pk}/students/")
        plain = page.context["codes"][0][2]
        self.assertIsNone(teacher.get(f"/teacher/room/{self.room.pk}/students/").context["codes"])
        self.assertRedirects(Client().post("/redeem/", {"student_code": "69100", "code": plain}), "/redeem/password/",
                             fetch_redirect_response=False)
        data = "รหัสนักเรียน,ชื่อ,นามสกุล\n69102,ฟ้า,ใส\n".encode("cp874")
        teacher.post(f"/teacher/room/{self.room.pk}/roster/", {"file": SimpleUploadedFile("a.csv", data)})
        self.assertTrue(RosterEntry.objects.filter(first_name="ฟ้า").exists())

    def test_suspended_cannot_login_and_login_throttled(self):
        CustomUser.objects.filter(pk=self.student.user_id).update(status="suspended")
        self.assertContains(Client().post("/login/", {"username": "69001", "password": PASSWORD}), "ระงับ")
        for _ in range(11):
            last = Client().post("/login/", {"username": "kru", "password": "x"})
        self.assertEqual(last.status_code, 302)
        self.assertEqual(Client().post("/login/", {"username": "kru", "password": PASSWORD})["Location"], "/login/")


class PermissionTest(BaseTest):
    def test_staff_username_messages_are_plain_thai(self):
        client = self.login(self.admin)
        data = {"first_name": "สมชาย", "role": "teacher", "status": "active", "password": PASSWORD}
        for name, text in (("ครูสมชาย", "ต้องเป็นภาษาอังกฤษ"), ("kru somchai", "ไม่เว้นวรรค"), ("kru", "มีคนใช้ชื่อผู้ใช้นี้แล้ว")):
            page = client.post("/system/users/new/", {**data, "username": name})
            self.assertIn(text, page.context["form"].errors["username"][0])
            self.assertNotContains(page, "Enter a valid")
        self.assertEqual(client.post("/system/users/new/", {**data, "username": "kru_somchai"}).status_code, 302)

    def test_every_role_limited_to_own_pages(self):
        areas = {"student": "/learn/", "teacher": "/teacher/", "researcher": "/research/", "admin": "/system/"}
        people = {"student": self.student, "teacher": self.teacher, "researcher": self.researcher, "admin": self.admin}
        for role, person in people.items():
            client = self.login(person)
            for area, path in areas.items():
                self.assertEqual(client.get(path).status_code, 200 if role == area else 403, (role, path))
        for path in areas.values():
            self.assertIn("/login/", Client().get(path)["Location"])

    def test_many_roles_one_at_a_time(self):
        CustomUser.objects.filter(pk=self.teacher.pk).update(also_admin=True, also_researcher=True)
        client = self.login(self.teacher)
        self.assertEqual(client.get("/teacher/").status_code, 200)
        self.assertEqual(client.get("/system/").status_code, 302)
        client.post("/role/", {"role": "admin"})
        self.assertEqual(client.get("/system/").status_code, 200)
        self.assertEqual(client.get(f"/teacher/student/{self.student.pk}/").status_code, 302)
        client.post("/role/", {"role": "student"})
        self.assertEqual(client.get("/learn/").status_code, 403)

    def test_teacher_sees_only_own_rooms(self):
        other = CustomUser.objects.create_user("kru2", role=Role.TEACHER)
        client = self.login(other)
        for path in (f"/teacher/room/{self.room.pk}/", f"/teacher/room/{self.room.pk}/report/?format=csv",
                     f"/teacher/student/{self.student.pk}/", f"/teacher/student/{self.student.pk}/work/1/"):
            self.assertEqual(client.get(path).status_code, 404, path)

    def test_files_only_for_owner_and_teacher(self):
        item = self.open("unit", 1)
        sent = works.submit_worksheet(self.student, item, upload("กานดา.pdf", b"%PDF-1.4 x"))
        self.assertNotIn("กานดา", sent.file.name)
        path = f"/file/work/{sent.pk}/"
        self.assertEqual(self.login(self.student).get(path).status_code, 200)
        self.assertEqual(self.login(self.teacher).get(path).status_code, 200)
        for who in (self.make_student("69002"), self.admin, self.researcher):
            self.assertEqual(self.login(who).get(path).status_code, 403)
        self.assertEqual(Client().get(path).status_code, 403)
        self.assertEqual(Client().get("/media/" + sent.file.name).status_code, 404)

    def test_admin_pages_have_no_scores_or_chat(self):
        self.sit(self.student, "pretest", 33)
        ChatMessage.objects.create(student=self.student, from_student=True, text="ข้อความลับเฉพาะ")
        client = self.login(self.admin)
        for path in ("/system/", "/system/users/", f"/system/users/{self.student.user_id}/", "/system/chatbot/"):
            self.assertNotContains(client.get(path), "ข้อความลับเฉพาะ")
            self.assertNotContains(client.get(path), "คะแนนรวม")

    def test_research_uses_code_not_name(self):
        self.sit(self.student, "pretest", 20)
        client = self.login(self.researcher)
        for path in ("/research/", "/research/group/experiment/", "/research/group/experiment/?format=csv"):
            body = client.get(path).content.decode()
            for secret in ("กานดา", "มีสุข", "69001"):
                self.assertNotIn(secret, body, path)
        self.assertIn(self.student.research_code, body)

    def test_post_needs_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.teacher)
        self.assertEqual(client.post(f"/teacher/room/{self.room.pk}/", {"what": "toggle"}).status_code, 403)


class LearningPathTest(BaseTest):
    def states(self):
        return [s["state"] for s in access.learning_path(self.student)]

    def test_order_and_teacher_switch(self):
        self.assertEqual(self.states(), ["waiting"] + ["locked"] * 5)
        for kind, no in (("pretest", None), ("unit", 2), ("posttest", None)):
            self.open(kind, no)
        self.assertEqual(self.states(), ["open"] + ["locked"] * 5)
        self.sit(self.student, "pretest", 10)
        self.assertEqual(self.states()[:3], ["done", "waiting", "locked"])
        self.open("unit", 1)
        self.finish_unit(self.student, 1)
        self.assertEqual(self.states()[:4], ["done", "done", "open", "locked"])
        client = self.login(self.student)
        self.assertEqual(client.get("/learn/unit/3/").status_code, 302)
        self.assertEqual(client.get("/exam/posttest/").status_code, 302)
        self.assertEqual(client.post("/exam/posttest/").status_code, 302)
        self.assertFalse(QuizAttempt.objects.filter(phase="posttest").exists())

    def test_consent_first(self):
        student = self.make_student("69003", consent=False)
        self.open("pretest")
        client = self.login(student)
        for path in ("/learn/", "/learn/unit/1/", "/exam/pretest/"):
            self.assertRedirects(client.get(path), "/learn/consent/")
        client.post("/learn/consent/", {})
        student.refresh_from_db()
        self.assertIsNone(student.consent_at)
        client.post("/learn/consent/", {"agree": "1"})
        self.assertEqual(client.get("/learn/").status_code, 200)

    def test_unapproved_quiz_cannot_open(self):
        client = self.login(self.teacher)
        item = ClassItem.objects.get(classroom=self.room, kind="pretest")
        url = f"/teacher/room/{self.room.pk}/"
        client.post(url, {"item": item.pk, "what": "toggle"})
        item.refresh_from_db()
        self.assertFalse(item.is_open)
        client.post(f"/teacher/quiz/{exams.main_quiz().pk}/", {"what": "approve"})
        client.post(url, {"item": item.pk, "what": "toggle"})
        item.refresh_from_db()
        self.assertTrue(item.is_open)

    def test_whole_unit_through_browser_requests(self):
        self.open("unit", 1)
        self.sit(self.student, "pretest", 10)
        client, lesson = self.login(self.student), Lesson.objects.get(lesson_no=1)
        pages = list(lesson.pages.all())
        self.assertRedirects(client.get("/learn/unit/1/page/3/"), "/learn/unit/1/")
        self.assertRedirects(client.get("/learn/unit/1/quiz/"), "/learn/unit/1/")
        for n, page in enumerate(pages, 1):
            url = f"/learn/unit/1/page/{n}/"
            self.assertEqual(client.get(url).status_code, 200)
            if page.is_activity:
                client.post(url)
                self.assertFalse(PageProgress.objects.get(page=page).done_at)
                data = content.parse_activity(page)
                good = {"choice": data["correct"]} if page.kind == "choice" else {
                    str(i): data["targets"].index(t) for i, (_, t) in enumerate(data["pairs"])}
                bad = {"choice": 0} if page.kind == "choice" else {**good, "0": (good["0"] + 1) % len(data["targets"])}

                def send(answer):
                    return client.post(f"/learn/check/{page.pk}/", json.dumps({"answer": answer}), "application/json").json()
                first, second = send(bad), send(bad)
                self.assertTrue(first["hint"] and first["review"] and not first["ok"])
                self.assertNotIn("explanation", first)
                self.assertTrue(second["explanation"])
                self.assertTrue(send(good)["ok"])
                self.assertFalse(PageProgress.objects.get(page=page).first_correct)
            client.post(url)
        self.assertEqual(LearningProgress.objects.get().last_page, pages[-1])
        self.assertContains(client.get("/learn/unit/1/quiz/"), "5")
        attempt_url = client.post("/learn/unit/1/quiz/")["Location"]
        self.assertRedirects(client.get("/learn/unit/1/page/1/"), attempt_url)
        client.post(attempt_url + "submit/")
        client.post("/learn/unit/1/worksheet/", {"file": upload("a.docx", b"PK\x03\x04abc")}, follow=True)
        self.assertIsNotNone(LearningProgress.objects.get().completed_at)
        self.assertEqual(access.learning_path(self.student)[1]["state"], "done")

    def test_study_time(self):
        self.open("unit", 1)
        client = self.login(self.student)
        LearningProgress.objects.create(student=self.student, lesson=Lesson.objects.get(lesson_no=1))

        def beat():
            client.post("/learn/beat/", json.dumps({"unit": 1}), "application/json")
        beat()
        StudyDay.objects.update(last_seen=timezone.now() - timedelta(seconds=30))
        beat()
        beat()
        self.assertIn(StudyDay.objects.get().seconds, (30, 31))
        StudyDay.objects.update(last_seen=timezone.now() - timedelta(minutes=20))
        beat()
        self.assertLess(LearningProgress.objects.get().seconds, 35)

    def test_markdown_is_safe(self):
        html = content.render_md("<script>alert(1)</script> [x](javascript:alert(1)) <img src=x onerror=alert(1)>")
        for bad in ("<script", "javascript:", "onerror"):
            self.assertNotIn(bad, html)
        self.assertEqual(content.youtube_id("https://evil.com/watch?v=abcdefghijk"), "")
        self.assertEqual(content.youtube_id("https://youtu.be/abcdefghijk?t=3"), "abcdefghijk")


class ExamTest(BaseTest):
    def begin(self):
        self.open("pretest")
        self.client = self.login(self.student)
        url = self.client.post("/exam/pretest/")["Location"]
        return QuizAttempt.objects.get(), url

    def save(self, url, answers, current=0):
        return self.client.post(url + "save/", json.dumps({"answers": answers, "current": current}), "application/json")

    def test_no_answers_or_scores_leak(self):
        attempt, url = self.begin()
        page = self.client.get(url)
        self.assertNotContains(page, "is_correct")
        self.assertNotIn("correct", json.dumps(page.context["exam_data"]))
        self.client.post(url + "submit/")
        done = self.client.get(url).content.decode()
        self.assertNotRegex(done, r"คะแนน\s*\d")
        row = self.client.get("/results/").context["rows"][0]
        self.assertEqual(row["parts"], [("แบบทดสอบ", None, 40)])
        ClassItem.objects.filter(kind="pretest").update(released_at=timezone.now())
        self.assertEqual(self.client.get("/results/").context["rows"][0]["parts"], [("แบบทดสอบ", 0, 40)])

    def test_resume_save_and_one_attempt(self):
        attempt, url = self.begin()
        q, choices = attempt.order[0]
        self.assertEqual(self.save(url, {q: choices[0]}, 1).json(), {"saved": [q]})
        self.save(url, {q: choices[1]}, 7)
        data = self.client.get(url).context["exam_data"]
        self.assertEqual((data["current"], data["questions"][0]["answer"]), (7, choices[1]))
        self.assertEqual(StudentAnswer.objects.count(), 1)
        self.assertEqual(self.client.post("/exam/pretest/")["Location"], url)
        self.client.post(url + "submit/")
        self.assertEqual(self.save(url, {q: choices[0]}).json(), {"closed": True})
        self.assertEqual(StudentAnswer.objects.get().choice_id, choices[1])
        self.client.post("/exam/pretest/")
        self.assertEqual(QuizAttempt.objects.count(), 1)

    def test_bad_answers_rejected(self):
        attempt, url = self.begin()
        other = Lesson.objects.get(lesson_no=1).unit_quiz.questions.first()
        self.assertEqual(self.save(url, {other.pk: other.choices.first().pk}).status_code, 400)
        self.assertEqual(self.save(url, {attempt.order[0][0]: attempt.order[1][1][0]}).status_code, 400)
        intruder = self.login(self.make_student("69004"))
        self.assertEqual(intruder.get(url).status_code, 404)

    def test_order_differs_between_students(self):
        quiz = exams.main_quiz()
        a = exams.start(self.student, quiz, "pretest")
        b = exams.start(self.make_student("69005"), quiz, "pretest")
        self.assertNotEqual(a.order, b.order)
        self.assertEqual({q for q, _ in a.order}, {q for q, _ in b.order})

    def test_timeout_keeps_answers_and_teacher_extends(self):
        attempt, url = self.begin()
        question = Question.objects.get(pk=attempt.order[0][0])
        self.save(url, {question.pk: question.choices.get(is_correct=True).pk})
        QuizAttempt.objects.update(deadline=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.save(url, {attempt.order[1][0]: attempt.order[1][1][0]}).json(), {"closed": True})
        self.client.get(url)
        attempt.refresh_from_db()
        self.assertEqual((attempt.status, attempt.score), ("timeout", 1))
        teacher, page = self.login(self.teacher), f"/teacher/student/{self.student.pk}/"
        teacher.post(page, {"what": "extend", "attempt": attempt.pk, "minutes": 10})
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "timeout", "ต้องระบุเหตุผล")
        teacher.post(page, {"what": "extend", "attempt": attempt.pk, "minutes": 10, "reason": "ไฟดับ"})
        self.assertContains(self.client.get(url), "exam")
        self.assertEqual(self.save(url, {attempt.order[1][0]: attempt.order[1][1][0]}).status_code, 200)
        self.assertTrue(ScoreLog.objects.filter(reason="ไฟดับ").exists())

    def test_absent_zero_needs_reason_and_can_undo(self):
        teacher, page = self.login(self.teacher), f"/teacher/student/{self.student.pk}/"
        data = {"what": "absent", "quiz": exams.main_quiz().pk, "phase": "pretest"}
        teacher.post(page, data)
        self.assertFalse(QuizAttempt.objects.exists())
        teacher.post(page, {**data, "reason": "ขาดสอบ"})
        attempt = QuizAttempt.objects.get()
        self.assertEqual((attempt.status, attempt.score), ("absent", 0))
        self.assertFalse(attempt.quiz.locked)
        teacher.post(page, {"what": "undo", "attempt": attempt.pk, "reason": "ลาป่วย"})
        self.assertFalse(QuizAttempt.objects.exists())
        self.assertEqual(ScoreLog.objects.count(), 2)

    def test_quiz_locked_after_start_and_import(self):
        quiz, teacher = exams.main_quiz(), self.login(self.teacher)
        head = ["คำถาม", "ก", "ข", "ค", "ง", "เฉลย"]
        unit = Lesson.objects.get(lesson_no=1).unit_quiz
        teacher.post(f"/teacher/quiz/{unit.pk}/", {"what": "import", "file": xlsx([head, ["q", "a", "b", "c", "d", "x"]])})
        self.assertEqual(unit.questions.count(), 5, "ไฟล์ผิดต้องไม่ลบชุดเดิม")
        teacher.post(f"/teacher/quiz/{unit.pk}/", {"what": "import", "file": xlsx([head] + [[f"q{i}", "a", "b", "c", "d", "ค"] for i in range(5)])})
        self.assertEqual(unit.questions.first().choices.get(is_correct=True).choice_text, "c")
        first = quiz.questions.first()
        exams.start(self.student, quiz, "pretest")
        teacher.post(f"/teacher/quiz/{quiz.pk}/", {"what": "delete", "question": first.pk})
        self.assertEqual(quiz.questions.count(), 40)
        self.assertEqual(teacher.get(f"/teacher/quiz/{quiz.pk}/question/{first.pk}/").status_code, 302)


class WorkTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.item = self.open("unit", 2)

    def due(self, **ago):
        self.item.due_at = timezone.now() - timedelta(**ago)
        self.item.save()

    def grade(self, score, **extra):
        return self.login(self.teacher).post(f"/teacher/student/{self.student.pk}/work/2/", {"what": "grade", "score": score, **extra})

    def test_file_rules(self):
        for bad in (upload("a.exe"), upload("a.accdb", b"not access"), upload("a.accdb", b""), upload("a.pdf", b"%PDF"), upload("accdb")):
            with self.assertRaises(ValueError):
                works.submit_worksheet(self.student, self.item, bad)
        with override_settings(MAX_UPLOAD_MB=0), self.assertRaises(ValueError):
            works.submit_worksheet(self.student, self.item, upload())
        self.assertFalse(Work.objects.filter(submissions__isnull=False).exists())

    def test_late_72_hours(self):
        self.due(hours=71)
        self.assertTrue(works.submit_worksheet(self.student, self.item, upload()).is_late)
        self.due(hours=73)
        second = self.make_student("69006")
        with self.assertRaises(ValueError):
            works.submit_worksheet(second, self.item, upload())
        self.assertEqual(works.worksheet_state(None, self.item)["code"], "review")
        self.assertIsNone(reports.student_rows(StudentProfile.objects.filter(pk=second.pk))[0]["units"][1]["sheet"])

    def test_one_revision_within_3_days_keeps_score(self):
        works.submit_worksheet(self.student, self.item, upload())
        with self.assertRaises(ValueError):
            works.submit_worksheet(self.student, self.item, upload())
        self.grade(7, send_back="1", feedback="ตรวจชนิดข้อมูลของ Phone")
        works.submit_worksheet(self.student, self.item, upload())
        work = Work.objects.get()
        self.assertEqual((work.score, work.submissions.count()), (7, 2))
        with self.assertRaises(ValueError):
            works.submit_worksheet(self.student, self.item, upload())
        late = self.make_student("69007")
        works.submit_worksheet(late, self.item, upload())
        Work.objects.filter(student=late).update(score=5, returned_at=timezone.now() - timedelta(days=3, minutes=1))
        with self.assertRaises(ValueError):
            works.submit_worksheet(late, self.item, upload())

    def test_grading_reasons_and_log(self):
        works.submit_worksheet(self.student, self.item, upload())
        self.grade(11)
        self.grade(0)
        self.grade("สิบ")
        self.assertIsNone(Work.objects.get().score)
        self.grade(8)
        self.grade(9)
        self.assertEqual(Work.objects.get().score, 8)
        self.grade(9, reason="รวมคะแนนผิด")
        self.assertEqual(Work.objects.get().score, 9)
        self.assertEqual(list(ScoreLog.objects.values_list("old", "new", "reason", "by__username")),
                         [("8", "9", "รวมคะแนนผิด", "kru"), ("", "8", "ตรวจครั้งแรก", "kru")])

    def test_no_file_only_when_checked_at_machine(self):
        self.grade(6, reason="ไฟล์เสีย")
        self.assertFalse(Work.objects.exists())
        self.grade(6, reason="ไฟล์เสีย", machine="1")
        self.assertEqual(Work.objects.get().score, 6)

    def test_skill_window_resend_and_pass_mark(self):
        for no in (1, 2, 3):
            self.open("unit", no)
        self.sit(self.student, "pretest", 10)
        for no in (1, 2, 3):
            self.finish_unit(self.student, no)
        self.sit(self.student, "posttest", 30)
        self.open("skill")
        client, teacher = self.login(self.student), self.login(self.teacher)
        self.assertNotContains(client.get("/skill/"), "ศูนย์ซ่อมคอมพิวเตอร์ของวิทยาลัยรับซ่อม")
        client.post("/skill/", {"what": "start"})
        work = Work.objects.get(lesson=None)
        self.assertEqual(work.deadline - work.started_at, timedelta(minutes=120))
        self.assertContains(client.get("/skill/"), "ศูนย์ซ่อมคอมพิวเตอร์ของวิทยาลัยรับซ่อม")
        self.assertRedirects(client.get("/learn/unit/1/"), "/skill/")
        client.post("/skill/", {"file": upload()})
        client.post("/skill/", {"file": upload()})
        self.assertEqual(work.submissions.count(), 1)
        page = f"/teacher/student/{self.student.pk}/work/0/"
        teacher.post(page, {"what": "resend", "minutes": 10, "reason": "เน็ตล่ม"})
        client.post("/skill/", {"file": upload()})
        self.assertEqual(work.submissions.count(), 2)
        marks = {"what": "grade", "s1": 3, "s2": 3, "s3": 3, "s4": 2, "s5": 2}
        teacher.post(page, {**marks, "s5": ""})
        work.refresh_from_db()
        self.assertIsNone(work.score)
        teacher.post(page, marks)
        before = reports.student_rows(StudentProfile.objects.filter(pk=self.student.pk))[0]
        self.assertEqual((before["skill"], before["passed"]), (13, False))
        teacher.post(page, {**marks, "s5": 3, "reason": "ตรวจทาน"})
        after = reports.student_rows(StudentProfile.objects.filter(pk=self.student.pk))[0]
        self.assertEqual((after["skill"], after["passed"], after["skill_percent"]), (14, True, 70))
        self.assertEqual((before["e1"], before["post"]), (after["e1"], after["post"]))

    def test_skill_expired_cannot_send(self):
        work = works.start_skill(self.student)
        Work.objects.update(deadline=timezone.now() - timedelta(seconds=1))
        work.refresh_from_db()
        with self.assertRaises(ValueError):
            works.submit_skill(work, upload())


class ReportTest(BaseTest):
    def group(self):
        """34 คน: E1 รวม 1,360/1,700 และ E2 รวม 1,088/1,360 ตามตัวอย่างในเอกสาร"""
        room = ClassRoom.objects.create(name="ห้อง 34", teacher=self.teacher, research_group="efficiency")
        people = [self.make_student(f"7{i:04}", room=room, group="efficiency") for i in range(34)]
        for s in people:
            self.finish_unit(s, 1, 4, 4)
            self.finish_unit(s, 2, 8, 8)
            self.finish_unit(s, 3, 8, 8)
            self.sit(s, "posttest", 32)
        return people

    def result(self):
        return reports.efficiency(reports.student_rows(StudentProfile.objects.filter(research_group="efficiency")))

    def test_e1_e2_example_and_incomplete(self):
        people = self.group()
        r = self.result()
        self.assertEqual((r["e1_sum"], r["e1_full"], r["e2_sum"], r["e2_full"]), (1360, 1700, 1088, 1360))
        self.assertEqual((r["e1"], r["e2"], r["passed"]), (Decimal("80.00"), Decimal("80.00"), True))
        attempt = QuizAttempt.objects.filter(student=people[0], phase="posttest")
        attempt.update(score=31)
        self.assertFalse(self.result()["passed"])
        attempt.delete()
        r = self.result()
        self.assertFalse(r["ready"])
        self.assertNotIn("e1", r)
        self.assertEqual([w["student"] for w in r["waiting"]], [people[0]])
        page = self.login(self.researcher).get("/research/group/efficiency/")
        self.assertContains(page, people[0].research_code)
        self.assertEqual(reports.efficiency(reports.student_rows(StudentProfile.objects.filter(
            research_group="experiment")))["n"], 1)

    def test_paired_comparison(self):
        rows = [{"pre": a, "post": b, "gain": b - a} for a, b in ((10, 30), (12, 28), (15, 33))]
        rows.append({"pre": 9, "post": None, "gain": None})
        r = reports.compare(rows)
        self.assertEqual((r["n"], r["df"], r["gain"]["mean"], r["gain"]["sd"], r["t"]), (3, 2, 18, 2.0, 15.588))

    def test_exports(self):
        CustomUser.objects.filter(pk=self.student.user_id).update(first_name="=HYPERLINK(1)")
        self.sit(self.student, "pretest", 21)
        client, path = self.login(self.teacher), f"/teacher/room/{self.room.pk}/report/?format="
        book = load_workbook(io.BytesIO(client.get(path + "xlsx").content))
        row = dict(zip(*[[c.value for c in r] for r in book.worksheets[0].iter_rows(max_row=2)]))
        self.assertEqual((row["รหัสนักเรียน"], row["ก่อนเรียน (40)"], row["หลังเรียน (40)"]), ("69001", 21, None))
        self.assertTrue(row["ชื่อ-สกุล"].startswith("'="))
        text = client.get(path + "csv").content.decode("utf-8-sig")
        self.assertEqual(list(csv.DictReader(io.StringIO(text)))[0]["ก่อนเรียน (40)"], "21")
        pdf = client.get(path + "pdf").content
        self.assertTrue(pdf.startswith(b"%PDF") and len(pdf) > 5000)


class ChatTest(BaseTest):
    def setUp(self):
        super().setUp()
        self.open("unit", 3)
        self.sit(self.student, "pretest", 10)
        self.client = self.login(self.student)

    def ask(self, text, client=None):
        return (client or self.client).post("/chat/", json.dumps({"text": text, "unit": 3}), "application/json")

    def test_closed_when_testing(self):
        fresh = self.make_student("69010")
        self.assertEqual(self.ask("คีย์หลักคืออะไร", self.login(fresh)).status_code, 403)
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 200)
        unit = exams.start(self.student, Lesson.objects.get(lesson_no=3).unit_quiz, "unit")
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 403)
        exams.finish(unit)
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 200)
        self.open("posttest")
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 403)
        self.assertEqual(self.client.get("/chat/").status_code, 403)
        self.sit(self.student, "posttest", 30)
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 200)
        self.open("skill")
        self.assertEqual(self.ask("คีย์หลักคืออะไร").status_code, 403)

    def test_answers_from_lessons_and_counts(self):
        data = self.ask("ขึ้นข้อความ No unique index found for the referenced field ทำอย่างไร").json()
        self.assertIn("ฝั่งหนึ่งยังไม่ใช่คีย์หลัก", data["message"]["text"])
        self.assertTrue(data["message"]["refs"])
        LearningProgress.objects.filter(lesson__lesson_no__lt=3).delete()
        for lesson in Lesson.objects.filter(lesson_no__lt=3):
            LearningProgress.objects.create(student=self.student, lesson=lesson, completed_at=timezone.now())
        self.client.post("/chat/", json.dumps({"text": "Foreign Key คืออะไร", "unit": 0}), "application/json")
        self.assertEqual(LearningProgress.objects.get(lesson__lesson_no=3).chat_count, 2)
        self.assertEqual(sum(TopicStat.objects.values_list("count", flat=True)), 2)

    def test_refuses_exam_copy(self):
        q = Question.objects.filter(quiz=exams.main_quiz()).first()
        text = q.question_text + "\n" + "\n".join(c.choice_text for c in q.choices.all())
        reply = self.ask(text).json()["message"]["text"]
        self.assertEqual(reply, chatbot.EXAM_REFUSAL)

    def test_personal_data_removed(self):
        data = self.ask("หนูชื่อ กานดา มีสุข รหัส 69001 โทร 081-555-0101 อีเมล a@b.com เชื่อมตารางไม่ได้").json()
        self.assertTrue(data["cleaned"])
        stored = ChatMessage.objects.filter(from_student=True).get().text
        for secret in ("กานดา", "มีสุข", "69001", "081", "a@b.com"):
            self.assertNotIn(secret, stored)

    @override_settings(OPENAI_API_KEY="test-key")
    def test_openai_request_and_failure(self):
        answer = mock.Mock(status_code=200)
        answer.json.return_value = {"choices": [{"message": {"content": "ลองดูคีย์หลักก่อนค่ะ"}}]}
        with mock.patch("appdblearn.services.chatbot.requests.post", return_value=answer) as post:
            self.assertIn("ลองดูคีย์หลัก", self.ask("กานดา เชื่อมตารางไม่ได้").json()["message"]["text"])
            body = json.dumps(post.call_args.kwargs["json"], ensure_ascii=False)
            self.assertNotIn("กานดา", body.split("เนื้อหาอ้างอิง")[0] + post.call_args.kwargs["json"]["messages"][-1]["content"])
            self.assertIn("ห้ามเฉลยข้อสอบ", body)
        import requests
        with mock.patch("appdblearn.services.chatbot.requests.post", side_effect=requests.Timeout):
            self.assertIn("เชื่อมต่อไม่ได้", self.ask("เชื่อมตารางไม่ได้").json()["message"]["text"])
        self.assertNotIn("เชื่อมตาราง", SystemLog.objects.filter(kind="chatbot").first().detail)

    def test_limits(self):
        self.assertEqual(self.ask("").status_code, 400)
        self.assertEqual(self.ask("ก" * 1001).status_code, 400)
        SystemSetting.objects.update(chatbot_daily_limit=1)
        self.ask("คีย์หลัก")
        self.assertEqual(self.ask("คีย์นอก").status_code, 400)

    def test_contact_teacher(self):
        data = {"lesson": Lesson.objects.get(lesson_no=3).pk, "step": "ลากเส้นเชื่อม", "message": "ช่วยด้วย"}
        self.assertIsNotNone(self.client.post("/contact/", {**data, "what": "preview"}).context["preview"])
        self.assertFalse(TeacherQuestion.objects.exists())
        self.client.post("/contact/", {**data, "what": "send"})
        teacher = self.login(self.teacher)
        self.assertContains(teacher.get("/teacher/questions/"), "ลากเส้นเชื่อม")
        teacher.post("/teacher/questions/", {"question": TeacherQuestion.objects.get().pk, "reply": "ปิดตารางก่อน"})
        self.assertContains(self.client.get("/contact/"), "ปิดตารางก่อน")


class RetentionTest(BaseTest):
    def test_chat_removed_after_30_days(self):
        for days in (31, 29):
            m = ChatMessage.objects.create(student=self.student, from_student=True, text=str(days))
            ChatMessage.objects.filter(pk=m.pk).update(created_at=timezone.now() - timedelta(days=days))
        self.login(self.student).get("/learn/")
        self.assertEqual(ChatMessage.objects.get().text, "29")

    def test_anonymize_and_purge(self):
        RosterEntry.objects.create(classroom=self.room, student_code="69001", first_name="กานดา", last_name="มีสุข")
        self.sit(self.student, "pretest", 20)
        self.sit(self.student, "posttest", 30)
        works.submit_worksheet(self.student, self.open("unit", 1), upload("กานดา.pdf", b"%PDF-1"))
        file = Work.objects.get().submissions.get().file
        client = self.login(self.researcher)
        client.post("/research/data/", {"what": "anonymize", "confirm": "ไม่"})
        self.assertTrue(RosterEntry.objects.exists())
        client.post("/research/data/", {"what": "anonymize", "confirm": "ลบข้อมูล"})
        self.student.refresh_from_db()
        self.assertEqual((self.student.student_code, str(self.student.user.last_name)), (self.student.research_code, ""))
        self.assertFalse(RosterEntry.objects.exists())
        self.assertEqual(QuizAttempt.objects.get(phase="pretest").score, 20)
        SystemSetting.objects.update(project_end_date=timezone.localdate() - timedelta(days=364))
        client.post("/research/data/", {"what": "purge", "confirm": "ลบข้อมูล"})
        self.assertTrue(QuizAttempt.objects.exists())
        SystemSetting.objects.update(project_end_date=timezone.localdate() - timedelta(days=365))
        with self.captureOnCommitCallbacks(execute=True):
            client.post("/research/data/", {"what": "purge", "confirm": "ลบข้อมูล"})
        self.assertFalse(QuizAttempt.objects.exists() or Work.objects.exists())
        self.assertFalse(file.storage.exists(file.name))
        self.assertEqual(GroupSummary.objects.get().data["กลุ่มทดลอง"]["ก่อนเรียนเฉลี่ย"], 20)

    def test_research_chat_off_by_default(self):
        ChatMessage.objects.create(student=self.student, from_student=True, text="ถามของกานดา")
        client = self.login(self.researcher)
        self.assertNotContains(client.get("/research/chats/"), "ถามของ")
        SystemSetting.objects.update(research_chat_enabled=True)
        page = client.get("/research/chats/")
        self.assertContains(page, "ถามของ[ชื่อ]")
        self.assertNotContains(page, "กานดา")


@settings_for_test
class FileDatabaseTest(World, TransactionTestCase):
    """งานที่ต้องใช้ธุรกรรมจริง: สำรอง กู้คืน และนักเรียนทั้งห้องใช้พร้อมกัน"""
    def setUp(self):
        cache.clear()
        type(self).build()

    def test_backup_and_restore(self):
        item = self.open("unit", 1)
        sent = works.submit_worksheet(self.student, item, upload("a.pdf", b"%PDF-1"))
        client = self.login(self.admin)
        client.post("/system/backups/", {"what": "create"})
        name = next(p.name for p in backup.listing() if p.name.startswith("backup-"))
        Work.objects.all().delete()
        sent.file.storage.delete(sent.file.name)
        CustomUser.objects.filter(pk=self.teacher.pk).update(first_name="หลังสำรอง")
        client.post("/system/backups/", {"what": "restore", "name": name})
        self.assertFalse(Work.objects.exists(), "ต้องพิมพ์ยืนยัน")
        client.post("/system/backups/", {"what": "restore", "name": name, "confirm": "กู้คืน"})
        self.assertEqual(CustomUser.objects.get(pk=self.teacher.pk).first_name, "ครู")
        self.assertTrue(sent.file.storage.exists(Work.objects.get().submissions.get().file.name))
        self.assertTrue(any(p.name.startswith("before-restore-") for p in backup.listing()))
        for bad in (b"junk", b"PK\x03\x04junk"):
            with self.assertRaises(ValueError):
                backup.restore(io.BytesIO(bad))
        self.assertEqual(client.get("/system/backups/..%2Fdb.sqlite3/").status_code, 404)

    def test_whole_class_at_once(self):
        """37 คนกดเริ่มสอบ บันทึกคำตอบ และส่งพร้อมกัน ต้องไม่มีใครเจอ database is locked"""
        self.open("pretest")
        people = [self.make_student(f"8{i:04}") for i in range(37)]
        clients, problems = [self.login(s) for s in people], []

        def sit(client):
            try:
                url = client.post("/exam/pretest/")["Location"]
                order = QuizAttempt.objects.get(pk=int(url.strip("/").split("/")[-1])).order
                for i, (q, choices) in enumerate(order[:6]):
                    r = client.post(url + "save/", json.dumps({"answers": {q: choices[0]}, "current": i}), "application/json")
                    if r.json() != {"saved": [q]}:
                        problems.append(r.content)
                client.post(url + "submit/")
            except Exception as error:
                problems.append(repr(error))
            finally:
                connection.close()

        threads = [Thread(target=sit, args=(c,)) for c in clients]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(problems, [])
        self.assertEqual(QuizAttempt.objects.filter(status="submitted").count(), 37)
        self.assertEqual(StudentAnswer.objects.count(), 37 * 6)
