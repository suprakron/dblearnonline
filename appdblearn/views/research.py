from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone

from ..forms import RetentionForm
from ..models import (AccountStatus, ChatMessage, GroupSummary, ResearchGroup, Role, StudentProfile, SystemLog,
                      SystemSetting, TopicStat)
from ..services import chatbot, exports, reports, retention
from .common import attempt_action, role_required
from .teacher import summary_table, topic_table

researcher_only = role_required(Role.RESEARCHER)
EXPECTED = {"efficiency": 34, "experiment": 37, "individual": 3, "small": 9}


def group_rows(group):
    return reports.student_rows(StudentProfile.objects.filter(research_group=group).exclude(
        user__status__in=[AccountStatus.PENDING, AccountStatus.RETURNED]))


@researcher_only
def home(request):
    groups = []
    for value, label in ResearchGroup.choices:
        if value == ResearchGroup.NONE:
            continue
        rows = group_rows(value)
        skills = [r["skill"] for r in rows if r["skill"] is not None]
        groups.append({"value": value, "label": label, "expected": EXPECTED[value], "n": len(rows),
                       "eff": reports.efficiency(rows), "compare": reports.compare(rows),
                       "skill": reports.describe(skills), "skill_passed": sum(s >= 14 for s in skills)})
    return render(request, "dblearn/research/home.html", {
        "main": groups[0], "trial": groups[1], "others": groups[2:], "groups": groups,
        "summaries": GroupSummary.objects.order_by("-created_at")})


@researcher_only
def group(request, value):
    if value not in EXPECTED:
        raise Http404
    label = ResearchGroup(value).label
    rows = group_rows(value)
    # เรียงตามรหัสวิจัย เพื่อไม่ให้เดาตัวคนจากลำดับรหัสนักเรียน
    rows.sort(key=lambda r: r["student"].research_code)
    eff, pair = reports.efficiency(rows), reports.compare(rows)
    fmt = request.GET.get("format")
    if fmt in ("xlsx", "csv", "pdf"):
        sheets = [("ข้อมูลรายคน", *reports.score_table(rows, anonymous=True))]
        if fmt != "csv":
            sheets.append(("สรุปกลุ่ม", *summary_table(rows)))
            done = eff["ready"]
            sheets.append(("E1E2 และก่อนหลังเรียน", ["รายการ", "ค่า"], [
                ["จำนวนคน", eff["n"]], ["E1", eff["e1"] if done else "คะแนนยังไม่ครบ"],
                ["E2", eff["e2"] if done else "คะแนนยังไม่ครบ"],
                ["ผลเทียบ 80/80", ("ผ่าน" if eff["passed"] else "ไม่ผ่าน") if done else "ยังสรุปไม่ได้"],
                ["ก่อนเรียน เฉลี่ย", pair["pre"]["mean"]], ["ก่อนเรียน S.D.", pair["pre"]["sd"]],
                ["หลังเรียน เฉลี่ย", pair["post"]["mean"]], ["หลังเรียน S.D.", pair["post"]["sd"]],
                ["ผลต่างเฉลี่ย", pair["gain"]["mean"]], ["t (paired)", pair["t"]], ["df", pair["df"]]]))
        return exports.export(fmt, sheets, f"research-{value}", f"ข้อมูลวิจัย {label}")
    topics = topic_table(TopicStat.objects.filter(research_group=value))
    return render(request, "dblearn/research/group.html", {
        "value": value, "label": label, "rows": rows, "eff": eff, "compare": pair, "expected": EXPECTED[value],
        "summary": summary_table(rows)[1], "topics": topics, "top": topics[0]["total"] if topics else 1})


@researcher_only
def chats(request):
    """ข้อความที่ตัดข้อมูลระบุตัวตนแล้ว เปิดดูได้เมื่อแจ้งไว้ในโครงการวิจัย"""
    if not SystemSetting.load().research_chat_enabled:
        return render(request, "dblearn/notice.html", {
            "title": "ยังไม่เปิดสิทธิ์ดูข้อความแชท",
            "text": "เปิดได้ที่หน้า “ระยะเวลาเก็บข้อมูล” เมื่อแจ้งไว้ในโครงการวิจัยและแจ้งนักเรียนแล้ว"})
    items = ChatMessage.objects.filter(created_at__gte=retention.chat_cutoff()).exclude(
        student__research_group=ResearchGroup.NONE).select_related("student__classroom", "student__user", "lesson")
    value = request.GET.get("group", "")
    if value in EXPECTED:
        items = items.filter(student__research_group=value)
    page = Paginator(items.order_by("-id"), 50).get_page(request.GET.get("page"))
    names = {}
    for m in page:
        room = m.student.classroom_id
        if room not in names:
            names[room] = chatbot.known_names(m.student)
        m.clean = chatbot.scrub(m.text, names[room])
    return render(request, "dblearn/research/chats.html", {
        "page": page, "value": value, "groups": [g for g in ResearchGroup.choices if g[0] in EXPECTED]})


@researcher_only
def data(request):
    """กำหนดเวลาเก็บ ลบตารางเชื่อมรหัส และลบข้อมูลเมื่อครบกำหนด"""
    form = RetentionForm(request.POST if request.POST.get("what") == "save" else None, instance=SystemSetting.load())
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "save" and form.is_valid():
            form.save()
            messages.success(request, "บันทึกแล้ว")
            return redirect("r_data")
        if what in ("anonymize", "purge"):
            if request.POST.get("confirm", "").strip() != "ลบข้อมูล":
                messages.error(request, "พิมพ์คำว่า ลบข้อมูล เพื่อยืนยัน")
            elif what == "anonymize":
                count = retention.anonymize(request.user)
                messages.success(request, f"ตัดข้อมูลระบุตัวตนแล้ว {count} คน")
            else:
                attempt_action(request, lambda: retention.purge_data(request.user) + 1,
                               "ลบข้อมูลรายบุคคลแล้ว เก็บเฉพาะผลสรุประดับกลุ่ม")
            return redirect("r_data")
    due = retention.data_due_date()
    return render(request, "dblearn/research/data.html", {
        "form": form, "due": due, "can_purge": bool(due and timezone.localdate() >= due),
        "linked": StudentProfile.objects.exclude(research_group="none").filter(anonymized_at=None).count(),
        "logs": SystemLog.objects.filter(kind="retention").select_related("by")[:30]})
