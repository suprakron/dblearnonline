from datetime import timedelta

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.db.models import Count, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from ..forms import ChatSettingForm, NewStaffForm, RoomForm, StaffForm, StudentAdminForm
from ..models import (AccountCode, ClassRoom, CustomUser, RightsRequest, Role, SystemLog, SystemSetting)
from ..services import accounts, backup, chatbot
from .common import attempt_action, form_page, role_required

admin_only = role_required(Role.ADMIN)


def record(request, kind, detail):
    SystemLog.objects.create(kind=kind, detail=detail[:500], by=request.user)


@admin_only
def home(request):
    return render(request, "dblearn/sysadmin/home.html", {
        "users": CustomUser.objects.values("role").annotate(n=Count("id")), "rooms": ClassRoom.objects.count(),
        "codes": AccountCode.objects.filter(code_hash="", used_at=None).count(),
        "requests": RightsRequest.objects.filter(resolved_at=None).count(),
        "last_backup": next(iter(backup.listing()), None), "has_key": bool(settings.OPENAI_API_KEY),
        "logs": SystemLog.objects.select_related("by")[:15]})


@admin_only
def users(request):
    q = request.GET.get("q", "").strip()
    items = CustomUser.objects.select_related("student_profile__classroom").order_by("role", "username")
    if q:
        items = items.filter(Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    return render(request, "dblearn/sysadmin/users.html", {"items": items[:300], "q": q})


@admin_only
def user_edit(request, pk=None):
    user = get_object_or_404(CustomUser, pk=pk) if pk else None
    if user and user.role == Role.STUDENT:
        profile = user.student_profile
        form = StudentAdminForm(request.POST or None, instance=user, initial={"classroom": profile.classroom})
    else:
        profile = None
        form = (StaffForm if user else NewStaffForm)(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        changed = form.save(commit=False)
        if user and pk == request.user.pk and (Role.ADMIN not in changed.roles or changed.status != "active"):
            messages.error(request, "ถอดสิทธิ์ผู้ดูแลหรือระงับบัญชีของตนเองไม่ได้")
            return redirect("a_user", pk)
        if "email" in form.changed_data:
            changed.email_verified = False
        if not user:
            changed.set_password(form.cleaned_data["password"])
        changed.save()
        if profile:
            profile.classroom = form.cleaned_data["classroom"]
            profile.save(update_fields=["classroom"])
        record(request, "account", f"{'แก้' if user else 'สร้าง'}บัญชี #{changed.pk} {changed.get_role_display()}")
        messages.success(request, "บันทึกบัญชีแล้ว")
        return redirect("a_users")
    return form_page(request, form, f"แก้บัญชี {user}" if user else "เพิ่มครูหรือผู้ดูแล", "a_users",
                     "ครูหนึ่งคนถือหลายบทบาทได้ แต่ใช้สิทธิ์ทีละบทบาท" if not profile else
                     f"รหัสนักเรียน {profile.student_code}")


@admin_only
def rooms(request):
    return render(request, "dblearn/sysadmin/rooms.html", {
        "items": ClassRoom.objects.select_related("teacher").annotate(n=Count("students"))})


@admin_only
def room_edit(request, pk=None):
    room = get_object_or_404(ClassRoom, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("what") == "delete" and room:
        if room.students.exists() or room.roster.exists():
            messages.error(request, "ห้องที่มีนักเรียนหรือรายชื่ออยู่ลบไม่ได้")
            return redirect("a_room", pk)
        room.delete()
        messages.success(request, "ลบห้องแล้ว")
        return redirect("a_rooms")
    form = RoomForm(request.POST or None, instance=room)
    if request.method == "POST" and form.is_valid():
        form.save()
        record(request, "room", f"บันทึกห้อง {form.instance}")
        messages.success(request, "บันทึกห้องแล้ว")
        return redirect("a_rooms")
    return form_page(request, form, f"แก้ห้อง {room}" if room else "เพิ่มห้องเรียน", "a_rooms",
                     danger="ลบห้องนี้" if room else "")


@admin_only
def codes(request):
    """ออกรหัสกู้บัญชีตามคำขอของครู และให้ผู้ดูแลส่งถึงนักเรียนโดยตรง"""
    shown = None
    if request.method == "POST":
        code = get_object_or_404(AccountCode, pk=request.POST.get("code"), used_at=None, purpose="recover")
        if request.POST.get("what") == "cancel":
            code.delete()
            messages.success(request, "ยกเลิกคำขอแล้ว")
            return redirect("a_codes")
        shown = {"code": accounts.issue_code(code, request.user), "for": code.user}
        record(request, "account", f"ออกรหัสกู้บัญชีให้บัญชี #{code.user_id}")
    return render(request, "dblearn/sysadmin/codes.html", {
        "shown": shown, "items": AccountCode.objects.filter(purpose="recover").select_related(
            "user__student_profile__classroom", "requested_by", "issued_by")[:60], "now": timezone.now()})


@admin_only
def rights(request):
    if request.method == "POST":
        item = get_object_or_404(RightsRequest, pk=request.POST.get("item"), resolved_at=None)
        item.answer, item.resolved_at = request.POST.get("answer", "")[:500] or "ดำเนินการแล้ว", timezone.now()
        item.save()
        messages.success(request, "บันทึกผลแล้ว")
        return redirect("a_rights")
    return render(request, "dblearn/sysadmin/rights.html", {"items": RightsRequest.objects.select_related("by")})


@admin_only
def chatbot_settings(request):
    form = ChatSettingForm(request.POST if request.POST.get("what") == "save" else None, instance=SystemSetting.load())
    if request.method == "POST":
        if request.POST.get("what") == "test":
            try:
                reply = chatbot.call_openai([{"role": "user", "content": "ตอบคำว่า พร้อม"}],
                                            SystemSetting.load().chatbot_model)
                messages.success(request, f"เชื่อมต่อได้ คำตอบทดสอบ: {reply[:80]}")
            except (requests.RequestException, ValueError, KeyError) as error:
                status = getattr(getattr(error, "response", None), "status_code", "")
                hint = {401: "คีย์ไม่ถูกต้อง", 404: "ไม่พบรุ่นที่ตั้งไว้", 429: "เกินโควตาหรือยอดเงินหมด"}.get(
                    status, "ตรวจอินเทอร์เน็ตของเซิร์ฟเวอร์")
                messages.error(request, f"เชื่อมต่อไม่ได้ ({type(error).__name__} {status}): {hint}")
            return redirect("a_chatbot")
        if form.is_valid():
            form.save()
            record(request, "chatbot", "แก้การตั้งค่าแชทบอท")
            messages.success(request, "บันทึกแล้ว")
            return redirect("a_chatbot")
    return render(request, "dblearn/sysadmin/chatbot.html", {"form": form, "has_key": bool(settings.OPENAI_API_KEY)})


@admin_only
def backups(request):
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "create":
            path = backup.create()
            record(request, "backup", f"สำรองข้อมูล {path.name}")
            messages.success(request, f"สำรองข้อมูลแล้ว: {path.name}")
        elif what == "delete":
            def remove():
                path = backup.path_of(request.POST.get("name", ""))
                path.unlink()
                record(request, "backup", f"ลบชุดสำรอง {path.name}")
            attempt_action(request, remove, "ลบชุดสำรองแล้ว")
        elif what == "restore":
            if request.POST.get("confirm", "").strip() != "กู้คืน":
                messages.error(request, "พิมพ์คำว่า กู้คืน เพื่อยืนยัน")
                return redirect("a_backups")
            try:
                source = request.FILES.get("file") or backup.path_of(request.POST.get("name", ""))
                safety = backup.restore(source)
            except ValueError as error:
                messages.error(request, str(error))
                return redirect("a_backups")
            SystemLog.objects.create(kind="backup", detail=f"กู้คืนข้อมูลแล้ว สำรองสถานะก่อนกู้คืนไว้ที่ {safety.name}")
            # ตารางเซสชันถูกแทนที่แล้ว ทุกคนต้องเข้าสู่ระบบใหม่
            logout(request)
            messages.success(request, f"กู้คืนแล้ว สถานะก่อนกู้คืนอยู่ใน {safety.name} เข้าสู่ระบบอีกครั้ง")
            return redirect("login")
        return redirect("a_backups")
    limit = timezone.now() - timedelta(days=SystemSetting.load().chat_retention_days)
    items = [{"name": p.name, "mb": p.stat().st_size / 1048576,
              "at": timezone.datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.get_current_timezone())}
             for p in backup.listing()]
    return render(request, "dblearn/sysadmin/backups.html", {"items": items, "old": [i for i in items if i["at"] < limit]})


@admin_only
def backup_download(request, name):
    try:
        path = backup.path_of(name)
    except ValueError:
        messages.error(request, "ไม่พบไฟล์สำรอง")
        return redirect("a_backups")
    record(request, "backup", f"ดาวน์โหลดชุดสำรอง {name}")
    return FileResponse(path.open("rb"), as_attachment=True, filename=name)
