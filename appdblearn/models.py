import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class Role(models.TextChoices):
    STUDENT = "student", "นักเรียน"
    TEACHER = "teacher", "ครูผู้สอน"
    RESEARCHER = "researcher", "ผู้วิจัย"
    ADMIN = "admin", "ผู้ดูแลระบบ"


class AccountStatus(models.TextChoices):
    PENDING = "pending", "รออนุมัติ"
    RETURNED = "returned", "ส่งกลับให้แก้ไข"
    ACTIVE = "active", "ใช้งาน"
    SUSPENDED = "suspended", "ระงับการใช้งาน"


class ResearchGroup(models.TextChoices):
    NONE = "none", "ไม่อยู่ในกลุ่มวิจัย"
    EFFICIENCY = "efficiency", "กลุ่มหาประสิทธิภาพ"
    EXPERIMENT = "experiment", "กลุ่มทดลอง"
    INDIVIDUAL = "individual", "ทดลองรายบุคคล"
    SMALL = "small", "ทดลองกลุ่มย่อย"


class AccountManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra):
        extra.setdefault("role", Role.ADMIN)
        return super().create_superuser(username, email, password, **extra)


class CustomUser(AbstractUser):
    prefix = models.CharField("คำนำหน้า", max_length=20, blank=True)
    role = models.CharField("บทบาทหลัก", max_length=20, choices=Role.choices, default=Role.STUDENT)
    # ครูคนเดียวถือได้หลายบทบาท แต่ใช้สิทธิ์ทีละบทบาท (ดู middleware.RoleMiddleware)
    also_admin = models.BooleanField("เป็นผู้ดูแลระบบด้วย", default=False)
    also_researcher = models.BooleanField("เป็นผู้วิจัยด้วย", default=False)
    status = models.CharField("สถานะ", max_length=20, choices=AccountStatus.choices, default=AccountStatus.ACTIVE)
    review_note = models.CharField("เหตุผลที่ส่งกลับ", max_length=500, blank=True)
    email_verified = models.BooleanField("ยืนยันอีเมลแล้ว", default=False)

    objects = AccountManager()

    def __str__(self):
        return f"{self.prefix}{self.get_full_name()}".strip() or self.username

    @property
    def roles(self):
        roles = [self.role]
        if self.role != Role.STUDENT:
            if self.also_researcher and Role.RESEARCHER not in roles:
                roles.append(Role.RESEARCHER)
            if self.also_admin and Role.ADMIN not in roles:
                roles.append(Role.ADMIN)
        return roles


class ClassRoom(models.Model):
    name = models.CharField("ชื่อห้อง", max_length=80, unique=True)
    term = models.CharField("ภาคเรียน", max_length=20, blank=True)
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True,
                                related_name="classrooms", verbose_name="ครูประจำห้อง")
    research_group = models.CharField("กลุ่มวิจัยของห้อง", max_length=20, choices=ResearchGroup.choices,
                                      default=ResearchGroup.NONE)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RosterEntry(models.Model):
    """รายชื่อที่ครูนำเข้า ใช้เทียบตอนอนุมัติบัญชี"""
    classroom = models.ForeignKey(ClassRoom, models.CASCADE, related_name="roster")
    student_code = models.CharField("รหัสนักเรียน", max_length=30, unique=True)
    prefix = models.CharField(max_length=20, blank=True)
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    research_group = models.CharField(max_length=20, choices=ResearchGroup.choices, default=ResearchGroup.NONE)

    class Meta:
        ordering = ["student_code"]


def new_research_code():
    while True:
        code = "S-" + "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(6))
        if not StudentProfile.objects.filter(research_code=code).exists():
            return code


class StudentProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, models.CASCADE, related_name="student_profile")
    student_code = models.CharField("รหัสนักเรียน", max_length=30, unique=True)
    classroom = models.ForeignKey(ClassRoom, models.PROTECT, related_name="students", verbose_name="ห้องเรียน")
    research_group = models.CharField("กลุ่มวิจัย", max_length=20, choices=ResearchGroup.choices,
                                      default=ResearchGroup.NONE)
    research_code = models.CharField("รหัสวิจัย", max_length=20, unique=True, default=new_research_code)
    consent_at = models.DateTimeField("รับทราบการเก็บข้อมูลเมื่อ", null=True, blank=True)
    anonymized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["student_code"]

    def __str__(self):
        return f"{self.student_code} {self.user}"


class AccountCode(models.Model):
    """รหัสใช้ครั้งเดียวสำหรับเปิดใช้บัญชีหรือกู้บัญชี เก็บเฉพาะค่าแฮช"""
    class Purpose(models.TextChoices):
        ACTIVATE = "activate", "เปิดใช้บัญชี"
        RECOVER = "recover", "กู้บัญชี"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, models.CASCADE, related_name="account_codes")
    purpose = models.CharField(max_length=10, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128, blank=True)
    note = models.CharField("วิธีที่ครูยืนยันตัวตน", max_length=300, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, related_name="+")
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    failed_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]


class Course(models.Model):
    course_code = models.CharField("รหัสวิชา", max_length=50, unique=True)
    course_name = models.CharField("ชื่อวิชา", max_length=255)
    course_description = models.TextField("คำอธิบายรายวิชา", blank=True)
    course_objective = models.TextField("จุดประสงค์รายวิชา", blank=True)
    total_hours = models.PositiveIntegerField("ชั่วโมงเรียน", default=0)

    def __str__(self):
        return f"{self.course_code} {self.course_name}"


class Lesson(models.Model):
    """หน่วยการเรียนรู้"""
    course = models.ForeignKey(Course, models.CASCADE, related_name="lessons")
    lesson_no = models.PositiveIntegerField("หน่วยที่", unique=True)
    lesson_title = models.CharField("ชื่อหน่วย", max_length=255)
    outcome = models.TextField("ผลลัพธ์การเรียนรู้", blank=True)
    completion_criteria = models.TextField("เกณฑ์จบหน่วย", blank=True)
    study_duration = models.PositiveIntegerField("เวลาเรียน (นาที)", default=0)
    worksheet_title = models.CharField("ชื่อใบงาน", max_length=255, blank=True)
    worksheet_body = models.TextField("คำสั่งใบงาน", blank=True)
    worksheet_score = models.PositiveIntegerField("คะแนนเต็มใบงาน", default=10)
    worksheet_ext = models.CharField("ชนิดไฟล์ที่รับ", max_length=50, default=".accdb",
                                     help_text="คั่นด้วยจุลภาค เช่น .pdf,.docx")
    published = models.BooleanField("เผยแพร่", default=True)

    class Meta:
        ordering = ["lesson_no"]

    def __str__(self):
        return f"หน่วยที่ {self.lesson_no} {self.lesson_title}"

    @property
    def extensions(self):
        return [e.strip().lower() for e in self.worksheet_ext.split(",") if e.strip()]

    @property
    def unit_quiz(self):
        return self.quizzes.first()


class LessonFile(models.Model):
    lesson = models.ForeignKey(Lesson, models.CASCADE, related_name="files")
    file_name = models.CharField("ชื่อที่แสดง", max_length=255)
    file = models.FileField("ไฟล์", upload_to="lesson_files/")

    class Meta:
        ordering = ["id"]


class LessonPage(models.Model):
    class Kind(models.TextChoices):
        CONTENT = "content", "เนื้อหาและภาพ"
        SLIDES = "slides", "สไลด์ (คั่นแต่ละแผ่นด้วยบรรทัด ---)"
        VIDEO = "video", "วิดีโอสาธิต"
        CHOICE = "choice", "กิจกรรม: เลือกตอบ"
        MATCH = "match", "กิจกรรม: จับคู่"
        DRAG = "drag", "กิจกรรม: ลากวาง"
        PRACTICE = "practice", "กิจกรรม: ฝึกปฏิบัติใน Access"

    lesson = models.ForeignKey(Lesson, models.CASCADE, related_name="pages")
    order = models.PositiveIntegerField("ลำดับ")
    title = models.CharField("ชื่อหน้า", max_length=255)
    kind = models.CharField("รูปแบบ", max_length=20, choices=Kind.choices, default=Kind.CONTENT)
    body = models.TextField("เนื้อหา (Markdown)", blank=True)
    image = models.ImageField("ภาพประกอบ", upload_to="lesson_images/", blank=True)
    video_url = models.URLField("ลิงก์วิดีโอ YouTube", blank=True)
    items = models.TextField("รายการของกิจกรรม", blank=True)
    hint = models.TextField("คำใบ้เมื่อตอบผิด", blank=True)
    explanation = models.TextField("คำอธิบายเหตุผล", blank=True)
    review_page = models.ForeignKey("self", models.SET_NULL, null=True, blank=True, related_name="+",
                                    verbose_name="หน้าที่ให้ย้อนทบทวน")

    class Meta:
        ordering = ["lesson", "order", "id"]

    def __str__(self):
        return f"{self.lesson.lesson_no}.{self.order} {self.title}"

    @property
    def is_activity(self):
        return self.kind in (self.Kind.CHOICE, self.Kind.MATCH, self.Kind.DRAG, self.Kind.PRACTICE)


class ClassItem(models.Model):
    """สวิตช์ของครูต่อห้อง: เปิดหน่วยหรือการสอบ กำหนดส่ง และอนุมัติให้เห็นคะแนน"""
    class Kind(models.TextChoices):
        PRETEST = "pretest", "แบบทดสอบก่อนเรียน"
        UNIT = "unit", "หน่วยการเรียนรู้"
        POSTTEST = "posttest", "แบบทดสอบหลังเรียน"
        SKILL = "skill", "ประเมินทักษะรายบุคคล"

    classroom = models.ForeignKey(ClassRoom, models.CASCADE, related_name="items")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    lesson = models.ForeignKey(Lesson, models.CASCADE, null=True, blank=True)
    is_open = models.BooleanField(default=False)
    due_at = models.DateTimeField("กำหนดส่งใบงาน", null=True, blank=True)
    released_at = models.DateTimeField("อนุมัติแสดงคะแนนเมื่อ", null=True, blank=True)
    released_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["classroom", "kind", "lesson"], name="uniq_class_unit"),
            models.UniqueConstraint(fields=["classroom", "kind"], condition=models.Q(lesson=None),
                                    name="uniq_class_item"),
        ]

    def __str__(self):
        return str(self.lesson) if self.lesson else self.get_kind_display()


class Quiz(models.Model):
    """ชุดหลัก (lesson ว่าง) ใช้ร่วมกันทั้งก่อนและหลังเรียน ส่วนชุดของหน่วยใช้คิด E1"""
    lesson = models.ForeignKey(Lesson, models.CASCADE, null=True, blank=True, related_name="quizzes")
    quiz_title = models.CharField("ชื่อแบบทดสอบ", max_length=255)
    time_limit = models.PositiveIntegerField("เวลา (นาที)", default=60)
    expected_count = models.PositiveIntegerField("จำนวนข้อตามแบบแผน", default=40)
    approved_at = models.DateTimeField("ครูยืนยันชุดข้อสอบเมื่อ", null=True, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")

    def __str__(self):
        return self.quiz_title

    @property
    def locked(self):
        """มีคนเริ่มทำแล้ว แก้ข้อสอบไม่ได้ เพื่อให้ทุกคนได้ชุดเดียวกัน"""
        return self.attempts.exclude(status=QuizAttempt.Status.ABSENT).exists()


class Question(models.Model):
    quiz = models.ForeignKey(Quiz, models.CASCADE, related_name="questions")
    question_no = models.PositiveIntegerField("ข้อที่")
    question_text = models.TextField("คำถาม")
    question_image = models.ImageField("ภาพประกอบ", upload_to="questions/", blank=True)

    class Meta:
        ordering = ["question_no", "id"]


class Choice(models.Model):
    question = models.ForeignKey(Question, models.CASCADE, related_name="choices")
    choice_text = models.TextField("ตัวเลือก")
    is_correct = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]


class QuizAttempt(models.Model):
    class Phase(models.TextChoices):
        PRETEST = "pretest", "ก่อนเรียน"
        POSTTEST = "posttest", "หลังเรียน"
        UNIT = "unit", "ระหว่างเรียน"

    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "กำลังทำ"
        SUBMITTED = "submitted", "ส่งแล้ว"
        TIMEOUT = "timeout", "หมดเวลา"
        ABSENT = "absent", "ครูยืนยันว่าไม่เข้าสอบ"

    quiz = models.ForeignKey(Quiz, models.PROTECT, related_name="attempts")
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="attempts")
    phase = models.CharField(max_length=10, choices=Phase.choices)
    order = models.JSONField("ลำดับข้อและตัวเลือกที่สุ่มให้", default=list)
    current = models.PositiveIntegerField("ข้อล่าสุด", default=0)
    started_at = models.DateTimeField(default=timezone.now)
    deadline = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    score = models.PositiveIntegerField(null=True, blank=True)
    full_score = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "quiz", "phase"], name="one_attempt_per_phase"),
        ]


class StudentAnswer(models.Model):
    attempt = models.ForeignKey(QuizAttempt, models.CASCADE, related_name="answers")
    question = models.ForeignKey(Question, models.PROTECT)
    choice = models.ForeignKey(Choice, models.PROTECT)
    answered_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["attempt", "question"], name="one_answer_per_question")]


class LearningProgress(models.Model):
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="progress")
    lesson = models.ForeignKey(Lesson, models.CASCADE)
    last_page = models.ForeignKey(LessonPage, models.SET_NULL, null=True, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)
    seconds = models.PositiveIntegerField("เวลาเรียนสะสม", default=0)
    chat_count = models.PositiveIntegerField("จำนวนครั้งที่ถามแชทบอท", default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student", "lesson"], name="one_progress_per_lesson")]


class PageProgress(models.Model):
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="page_progress")
    page = models.ForeignKey(LessonPage, models.CASCADE)
    done_at = models.DateTimeField(null=True, blank=True)
    tries = models.PositiveIntegerField(default=0)
    first_correct = models.BooleanField(null=True)
    last_answer = models.JSONField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student", "page"], name="one_progress_per_page")]


class StudyDay(models.Model):
    """การเข้าเรียนรายวัน"""
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="study_days")
    date = models.DateField()
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)
    seconds = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student", "date"], name="one_study_day")]


def skill_score(label):
    return models.PositiveSmallIntegerField(label, null=True, blank=True,
                                            validators=[MinValueValidator(0), MaxValueValidator(4)])


class SkillTask(models.Model):
    """โจทย์ประเมินทักษะรายบุคคล (แถวเดียว)"""
    title = models.CharField("ชื่องาน", max_length=255)
    body = models.TextField("โจทย์ (Markdown)")
    time_limit = models.PositiveIntegerField("เวลา (นาที)", default=120)


class Work(models.Model):
    """ใบงานของหน่วย หรืองานประเมินทักษะ (lesson ว่าง) ของนักเรียนหนึ่งคน"""
    LATE_WINDOW = timedelta(hours=72)
    REVISE_WINDOW = timedelta(days=3)
    SKILLS = [
        ("s1", "การออกแบบโครงสร้างฐานข้อมูล"),
        ("s2", "การสร้างฐานข้อมูลและตารางข้อมูล"),
        ("s3", "การกำหนดคีย์หลักและคีย์นอก"),
        ("s4", "การสร้างความสัมพันธ์ระหว่างตาราง"),
        ("s5", "การจัดการข้อมูลภายในฐานข้อมูล"),
    ]
    SKILL_PASS = 14

    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="works")
    lesson = models.ForeignKey(Lesson, models.PROTECT, null=True, blank=True)
    started_at = models.DateTimeField("เริ่มประเมินทักษะเมื่อ", null=True, blank=True)
    deadline = models.DateTimeField("หมดเวลาประเมินทักษะ", null=True, blank=True)
    resend_until = models.DateTimeField("ครูอนุญาตให้ส่งซ้ำถึง", null=True, blank=True)
    score = models.PositiveSmallIntegerField("คะแนน", null=True, blank=True)
    s1 = skill_score("ด้านที่ 1")
    s2 = skill_score("ด้านที่ 2")
    s3 = skill_score("ด้านที่ 3")
    s4 = skill_score("ด้านที่ 4")
    s5 = skill_score("ด้านที่ 5")
    machine_checked = models.BooleanField("ครูตรวจการปฏิบัติที่เครื่องแล้ว", default=False)
    criteria_met = models.BooleanField("ผ่านเกณฑ์จบหน่วย", null=True)
    feedback = models.TextField("ข้อเสนอแนะ", blank=True)
    graded_at = models.DateTimeField(null=True, blank=True)
    graded_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")
    returned_at = models.DateTimeField("ส่งคืนให้แก้เมื่อ", null=True, blank=True)
    revision_feedback = models.TextField("ข้อเสนอแนะต่อฉบับแก้", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "lesson"], name="one_work_per_lesson"),
            models.UniqueConstraint(fields=["student"], condition=models.Q(lesson=None), name="one_skill_work"),
        ]

    @property
    def is_skill(self):
        return self.lesson_id is None

    @property
    def full_score(self):
        return 20 if self.is_skill else self.lesson.worksheet_score

    @property
    def first_file(self):
        return next((s for s in self.submissions.all() if s.revision == 0), None)

    @property
    def revised_file(self):
        return next((s for s in self.submissions.all() if s.revision == 1), None)


def submission_path(instance, filename):
    # ไม่ใช้ชื่อนักเรียนหรือชื่อไฟล์เดิมในพาธ
    return f"submissions/{uuid.uuid4().hex}{'.' + filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''}"


class Submission(models.Model):
    work = models.ForeignKey(Work, models.CASCADE, related_name="submissions")
    revision = models.PositiveSmallIntegerField(default=0, help_text="0 ฉบับแรก, 1 ฉบับแก้, 2 ขึ้นไป ส่งซ้ำเพราะระบบขัดข้อง")
    file = models.FileField(upload_to=submission_path)
    original_name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    submitted_at = models.DateTimeField(default=timezone.now)
    is_late = models.BooleanField(default=False)

    class Meta:
        ordering = ["revision"]
        constraints = [models.UniqueConstraint(fields=["work", "revision"], name="one_file_per_revision")]


class ScoreLog(models.Model):
    """ประวัติการให้และแก้คะแนน บันทึกเพิ่มอย่างเดียว"""
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="score_logs")
    item = models.CharField(max_length=120)
    old = models.CharField(max_length=120, blank=True)
    new = models.CharField(max_length=120)
    reason = models.CharField(max_length=500)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, related_name="+")
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]


class KnowledgeItem(models.Model):
    """คำถามที่พบบ่อยและคู่มือ Access ที่แชทบอทใช้อ้างอิง เพิ่มจากเนื้อหาบทเรียน"""
    class Source(models.TextChoices):
        FAQ = "faq", "คำถามที่พบบ่อย"
        MANUAL = "manual", "คู่มือ Microsoft Access"

    source = models.CharField("แหล่งข้อมูล", max_length=10, choices=Source.choices, default=Source.FAQ)
    lesson = models.ForeignKey(Lesson, models.CASCADE, null=True, blank=True, verbose_name="หน่วย")
    question = models.CharField("คำถามหรือหัวข้อ", max_length=300)
    answer = models.TextField("คำตอบ")

    class Meta:
        ordering = ["lesson", "id"]


class ChatMessage(models.Model):
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="chat_messages")
    lesson = models.ForeignKey(Lesson, models.SET_NULL, null=True, blank=True)
    from_student = models.BooleanField()
    text = models.TextField()
    refs = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["id"]


class TopicStat(models.Model):
    """สถิติหัวข้อที่ถาม ไม่มีข้อมูลระบุตัวนักเรียน"""
    date = models.DateField()
    classroom = models.ForeignKey(ClassRoom, models.CASCADE)
    research_group = models.CharField(max_length=20, choices=ResearchGroup.choices)
    topic = models.CharField(max_length=80)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["date", "classroom", "research_group", "topic"],
                                               name="one_topic_stat")]


class TeacherQuestion(models.Model):
    student = models.ForeignKey(StudentProfile, models.CASCADE, related_name="teacher_questions")
    lesson = models.ForeignKey(Lesson, models.SET_NULL, null=True, blank=True)
    technical = models.BooleanField("ปัญหาทางเทคนิคระหว่างสอบ", default=False)
    step = models.CharField("ขั้นตอนที่ติดปัญหา", max_length=300)
    error_text = models.TextField("ข้อความแจ้งข้อผิดพลาด", blank=True)
    message = models.TextField("รายละเอียด", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reply = models.TextField("คำตอบของครู", blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")
    seen = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]


class RightsRequest(models.Model):
    """ครูขอปรับสิทธิ์ให้ผู้ดูแลระบบดำเนินการ รวมถึงแจ้งปัญหาสำรองข้อมูล"""
    by = models.ForeignKey(settings.AUTH_USER_MODEL, models.CASCADE, related_name="+")
    detail = models.TextField("รายละเอียด")
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    answer = models.CharField("ผลการดำเนินการ", max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]


class SystemSetting(models.Model):
    chatbot_enabled = models.BooleanField("เปิดใช้ DB Buddy", default=True)
    chatbot_model = models.CharField("รุ่นของ ChatGPT", max_length=60, default="gpt-4o-mini")
    chatbot_daily_limit = models.PositiveIntegerField("ถามได้สูงสุดต่อคนต่อวัน", default=80)
    registration_enabled = models.BooleanField("เปิดให้นักเรียนสมัครเอง", default=True)
    line_group_url = models.URLField("ลิงก์กลุ่ม LINE รายวิชา", blank=True)
    research_chat_enabled = models.BooleanField(
        "ให้ผู้วิจัยดูข้อความแชทที่ตัดข้อมูลระบุตัวตนแล้ว", default=False,
        help_text="เปิดเฉพาะเมื่อแจ้งไว้ในโครงการวิจัยและแจ้งนักเรียนแล้ว")
    chat_retention_days = models.PositiveIntegerField("เก็บข้อความแชทกี่วัน", default=30)
    data_retention_days = models.PositiveIntegerField("เก็บคะแนน ไฟล์งาน และสถิติกี่วันหลังจบโครงการ", default=365)
    project_end_date = models.DateField("วันสิ้นสุดโครงการวิจัย", null=True, blank=True)

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class SystemLog(models.Model):
    """เหตุการณ์ของระบบสำหรับผู้ดูแล ห้ามใส่ข้อความแชทหรือคะแนน"""
    kind = models.CharField(max_length=30)
    detail = models.CharField(max_length=500)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, models.SET_NULL, null=True, blank=True, related_name="+")
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at", "-id"]


class GroupSummary(models.Model):
    """ผลสรุประดับกลุ่มที่เก็บไว้หลังลบข้อมูลรายบุคคล"""
    created_at = models.DateTimeField(auto_now_add=True)
    data = models.JSONField()
