import random
from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand
from django.db import transaction

from ...models import (Choice, Course, KnowledgeItem, Lesson, LessonFile, LessonPage, Question, Quiz, SkillTask,
                       SystemSetting)
from ...seed.lessons import COURSE, KNOWLEDGE, SKILL, UNITS
from ...seed.quizzes import MAIN, UNIT_QUIZZES

FILES = Path(__file__).resolve().parents[2] / "seed" / "files"
SAMPLES = {1: [("แบบฟอร์มใบงานที่ 1", "worksheet-1.docx")],
           2: [("ข้อมูลตัวอย่างร้านค้า (Excel)", "shop-sample.xlsx")],
           3: [("ข้อมูลตัวอย่างร้านค้า (Excel)", "shop-sample.xlsx")]}


def add_quiz(lesson, title, minutes, items):
    quiz = Quiz.objects.create(lesson=lesson, quiz_title=title, time_limit=minutes, expected_count=len(items))
    rng = random.Random(title)
    for number, (text, *options) in enumerate(items, 1):
        question = Question.objects.create(quiz=quiz, question_no=number, question_text=text)
        order = list(range(4))
        rng.shuffle(order)
        for i in order:
            Choice.objects.create(question=question, choice_text=options[i], is_correct=i == 0)


class Command(BaseCommand):
    help = "ใส่เนื้อหา 3 หน่วยและข้อสอบตัวอย่าง ทำครั้งเดียวตอนติดตั้ง ไม่ทับของเดิม"

    @transaction.atomic
    def handle(self, **options):
        if Lesson.objects.exists():
            self.stdout.write("มีบทเรียนอยู่แล้ว ไม่ได้เปลี่ยนแปลงอะไร")
            return
        SystemSetting.load()
        course = Course.objects.create(course_code="21910-2012", **COURSE)
        add_quiz(None, "แบบทดสอบวัดผลสัมฤทธิ์ (ก่อนและหลังเรียน)", 60, MAIN)
        minutes = {1: 30, 2: 60, 3: 60}
        for data in UNITS:
            data = dict(data)
            pages = data.pop("pages")
            lesson = Lesson.objects.create(course=course, **data)
            made = {}
            for order, page in enumerate(pages, 1):
                page = dict(page)
                review = page.pop("review", None)
                made[page["title"]] = LessonPage.objects.create(lesson=lesson, order=order,
                                                                review_page=made[review] if review else None, **page)
            no = lesson.lesson_no
            add_quiz(lesson, f"แบบทดสอบหน่วยที่ {no}", minutes[no], UNIT_QUIZZES[no])
            for name, filename in SAMPLES[no]:
                with open(FILES / filename, "rb") as handle:
                    LessonFile.objects.create(lesson=lesson, file_name=name, file=File(handle, filename))
        SkillTask.objects.create(**SKILL)
        for source, no, question, answer in KNOWLEDGE:
            KnowledgeItem.objects.create(source=source, question=question, answer=answer,
                                         lesson=Lesson.objects.filter(lesson_no=no).first() if no else None)
        self.stdout.write(self.style.SUCCESS("ใส่เนื้อหาแล้ว ครูต้องยืนยันชุดข้อสอบก่อนเปิดสอบ"))
