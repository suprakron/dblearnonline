"""ข้อมูลทดลองสำหรับฝึกใช้ระบบ ห้ามใช้กับฐานข้อมูลที่เก็บข้อมูลวิจัยจริง"""
import random
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ...models import (ClassRoom, CustomUser, LearningProgress, Lesson, PageProgress, Quiz, QuizAttempt, Role,
                       StudentAnswer, StudentProfile, StudyDay, TopicStat, Work)
from ...services import access, exams

PASSWORD = "demo-Access-2569"


class Command(BaseCommand):
    help = "สร้างครู ผู้ดูแล และนักเรียนสมมติ 2 ห้อง ใช้ได้เฉพาะฐานข้อมูลที่ยังไม่มีนักเรียน"

    def handle(self, **options):
        if StudentProfile.objects.exists():
            raise CommandError("มีนักเรียนในระบบแล้ว จึงไม่เพิ่มข้อมูลทดลอง")
        if not Lesson.objects.exists():
            raise CommandError("รัน setup_course ก่อน")
        rng = random.Random(7)
        CustomUser.objects.create_user("demo_admin", password=PASSWORD, first_name="ผู้ดูแล", last_name="ทดลอง", role=Role.ADMIN)
        teacher = CustomUser.objects.create_user("demo_teacher", password=PASSWORD, first_name="ครู", last_name="ทดลอง",
                                                 role=Role.TEACHER, also_researcher=True, also_admin=True)
        now = timezone.now()
        Quiz.objects.update(approved_at=now, approved_by=teacher)
        lessons = list(Lesson.objects.all())
        for group, size, prefix in (("efficiency", 34, "D1"), ("experiment", 37, "D2")):
            room = ClassRoom.objects.create(name=f"ห้องทดลอง {prefix}", term="ตัวอย่าง", teacher=teacher, research_group=group)
            for item in access.class_items(room):
                item.is_open = item.kind in ("pretest", "unit")
                item.save()
            for n in range(1, size + 1):
                code = f"{prefix}{n:03}"
                user = CustomUser(username=code, first_name=f"นักเรียน{n}", last_name=f"สมมติ{prefix}", role=Role.STUDENT)
                # ใช้แฮชเดียวกันทั้งชุดเพื่อให้สร้างเร็ว
                user.password = teacher.password
                user.save()
                student = StudentProfile.objects.create(user=user, student_code=code, classroom=room, research_group=group)
                if n == size:
                    continue  # คนสุดท้ายยังไม่เริ่ม ใช้ลองเส้นทางตั้งแต่ต้น
                student.consent_at = now - timedelta(days=30)
                student.save()
                skill = rng.uniform(0.72, 0.95)
                self.attempt(student, exams.main_quiz(), "pretest", skill * 0.5, rng)
                if n == size - 1:
                    continue  # รองสุดท้ายอยู่ที่หน่วย 1
                for lesson in lessons:
                    self.attempt(student, lesson.unit_quiz, "unit", skill, rng)
                    PageProgress.objects.bulk_create(PageProgress(student=student, page=p, done_at=now, tries=1)
                                                     for p in lesson.pages.all())
                    full = lesson.worksheet_score
                    Work.objects.create(student=student, lesson=lesson, score=min(full, round(full * skill + rng.random())),
                                        graded_at=now, graded_by=teacher, machine_checked=True)
                    LearningProgress.objects.create(student=student, lesson=lesson, completed_at=now,
                                                    seconds=rng.randint(6000, 15000), chat_count=rng.randint(0, 15))
                self.attempt(student, exams.main_quiz(), "posttest", skill, rng)
                parts = [min(4, max(1, round(4 * skill + rng.uniform(-1, .6)))) for _ in range(5)]
                Work.objects.create(student=student, score=sum(parts), graded_at=now, graded_by=teacher, started_at=now,
                                    deadline=now, **{f"s{i + 1}": v for i, v in enumerate(parts)})
                for d in range(5):
                    StudyDay.objects.create(student=student, date=(now - timedelta(days=7 * d)).date(), seconds=rng.randint(5000, 13000))
            for topic, count in (("ความสัมพันธ์ระหว่างตาราง", 48), ("คีย์นอก", 31), ("ข้อความแจ้งข้อผิดพลาด", 27), ("ชนิดข้อมูล", 15)):
                TopicStat.objects.create(date=now.date(), classroom=room, research_group=group, topic=topic, count=count)
        self.stdout.write(self.style.SUCCESS(f"บัญชีทดลอง demo_teacher, demo_admin, D1034, D2037 รหัสผ่าน {PASSWORD}"))

    def attempt(self, student, quiz, phase, chance, rng):
        attempt = exams.start(student, quiz, phase)
        answers = []
        for question in quiz.questions.prefetch_related("choices"):
            choices = list(question.choices.all())
            right = next(c for c in choices if c.is_correct)
            pick = right if rng.random() < chance else rng.choice([c for c in choices if c != right])
            answers.append(StudentAnswer(attempt=attempt, question=question, choice=pick))
        StudentAnswer.objects.bulk_create(answers)
        exams.finish(attempt)
