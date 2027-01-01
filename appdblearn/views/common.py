from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect, render

from ..models import Role
from ..services import access


def role_required(role):
    """ตรวจบทบาทที่กำลังใช้ ไม่ใช่แค่บทบาทที่บัญชีมี"""
    def decorator(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if request.headers.get("X-Requested-With") == "fetch":
                    return JsonResponse({"error": "หมดเวลาเข้าสู่ระบบ ให้เข้าสู่ระบบใหม่"}, status=401)
                return redirect_to_login(request.get_full_path())
            if request.role is None:
                return redirect("pending")
            if request.role != role:
                if role in request.user.roles:
                    messages.info(request, f"หน้านี้ใช้บทบาท{Role(role).label} เปลี่ยนบทบาทที่มุมขวาบนก่อน")
                    return redirect("dashboard")
                raise PermissionDenied
            if role == Role.STUDENT and request.student is None:
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return inner
    return decorator


def learning(view):
    """หน้าบทเรียน: ต้องรับทราบคำชี้แจงแล้ว และไม่ได้กำลังสอบ"""
    @wraps(view)
    @role_required(Role.STUDENT)
    def inner(request, *args, **kwargs):
        if not request.student.consent_at:
            return redirect("consent")
        exam = access.active_exam(request.student)
        if exam:
            messages.info(request, "กำลังอยู่ระหว่างการสอบ บทเรียนจะเปิดอีกครั้งเมื่อส่งแล้ว")
            return redirect(exam_url(exam))
        return view(request, *args, **kwargs)
    return inner


def exam_url(exam):
    from django.urls import reverse
    return reverse("attempt", args=[exam.pk]) if hasattr(exam, "phase") else reverse("skill")


def form_page(request, form, title, back, intro="", button="บันทึก", danger=""):
    return render(request, "dblearn/form.html", {"form": form, "title": title, "back": back, "intro": intro,
                                                 "button": button, "danger": danger})


def attempt_action(request, action, success):
    """เรียกงานที่อาจขึ้น ValueError แล้วแจ้งผลเป็นข้อความ"""
    try:
        result = action()
    except ValueError as error:
        messages.error(request, str(error))
        return None
    messages.success(request, success(result) if callable(success) else success)
    return result if result is not None else True
