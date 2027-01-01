"""ลบข้อมูลเมื่อครบกำหนด และตัดข้อมูลระบุตัวตนออกจากชุดวิจัย"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from ..models import (AccountCode, ChatMessage, GroupSummary, LearningProgress, PageProgress, QuizAttempt,
                      ResearchGroup, RosterEntry, ScoreLog, StudentProfile, StudyDay, Submission, SystemLog,
                      SystemSetting, TeacherQuestion, TopicStat, Work)
from . import reports


def chat_cutoff():
    return timezone.now() - timedelta(days=SystemSetting.load().chat_retention_days)


def purge_chat():
    """ข้อความแชทและคำถามถึงครูที่เกินกำหนด เรียกอัตโนมัติวันละครั้งเมื่อมีคนใช้ระบบ"""
    cutoff = chat_cutoff()
    chats, _ = ChatMessage.objects.filter(created_at__lt=cutoff).delete()
    asks, _ = TeacherQuestion.objects.filter(created_at__lt=cutoff).delete()
    if chats or asks:
        SystemLog.objects.create(kind="retention", detail=f"ลบข้อความแชท {chats} รายการ คำถามถึงครู {asks} รายการ")
    return chats, asks


def data_due_date():
    conf = SystemSetting.load()
    return conf.project_end_date + timedelta(days=conf.data_retention_days) if conf.project_end_date else None


def group_students(group):
    return StudentProfile.objects.filter(research_group=group)


def anonymize(by):
    """ลบตารางเชื่อมรหัสกับชื่อจริง: แทนข้อมูลระบุตัวตนทุกที่ด้วยรหัสวิจัย ย้อนกลับไม่ได้"""
    students = StudentProfile.objects.exclude(research_group=ResearchGroup.NONE).filter(
        anonymized_at=None).select_related("user")
    with transaction.atomic():
        count = 0
        for s in students:
            RosterEntry.objects.filter(student_code=s.student_code).delete()
            user = s.user
            user.username = user.first_name = s.research_code
            user.prefix = user.last_name = user.email = user.review_note = ""
            user.email_verified = user.is_active = False
            user.set_unusable_password()
            user.save()
            AccountCode.objects.filter(user=user).delete()
            s.student_code, s.anonymized_at = s.research_code, timezone.now()
            s.save()
            TeacherQuestion.objects.filter(student=s).delete()
            for file in Submission.objects.filter(work__student=s):
                file.original_name = f"{s.research_code}.{file.original_name.rsplit('.', 1)[-1]}"
                file.save(update_fields=["original_name"])
            count += 1
        SystemLog.objects.create(kind="retention", by=by, detail=f"ลบตารางเชื่อมรหัสกับชื่อจริง {count} คน")
    return count


def purge_data(by):
    """ลบคะแนน คำตอบ ไฟล์งาน และสถิติรายบุคคล หลังเก็บผลสรุประดับกลุ่มไว้"""
    due = data_due_date()
    if not due or timezone.localdate() < due:
        raise ValueError("ยังไม่ครบกำหนดเก็บข้อมูล")
    summary = {}
    for group, label in ResearchGroup.choices:
        rows = reports.student_rows(group_students(group))
        if rows and group != ResearchGroup.NONE:
            eff, pair = reports.efficiency(rows), reports.compare(rows)
            summary[label] = {
                "จำนวน": len(rows), "E1": str(eff.get("e1", "")), "E2": str(eff.get("e2", "")),
                "ก่อนเรียนเฉลี่ย": pair["pre"]["mean"], "หลังเรียนเฉลี่ย": pair["post"]["mean"],
                "ทักษะเฉลี่ย": reports.describe([r["skill"] for r in rows])["mean"]}
    files = list(Submission.objects.all())
    with transaction.atomic():
        GroupSummary.objects.create(data=summary)
        for model in (QuizAttempt, Submission, Work, LearningProgress, PageProgress, StudyDay, ScoreLog,
                      TopicStat, ChatMessage, TeacherQuestion):
            model.objects.all().delete()
        SystemLog.objects.create(kind="retention", by=by,
                                 detail=f"ลบข้อมูลรายบุคคลครบกำหนด รวมไฟล์งาน {len(files)} ไฟล์")
        transaction.on_commit(lambda: [f.file.delete(save=False) for f in files])
    return len(files)
