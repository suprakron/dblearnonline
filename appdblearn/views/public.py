from django.contrib import messages
from django.contrib.auth import login, views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import (ChangePasswordForm, EmailForm, LoginForm, NewPasswordForm, ProfileFields, RedeemForm, RegisterForm,
                     VerifiedResetForm)
from ..models import AccountStatus, ClassRoom, Course, CustomUser, Lesson, Role, StudentProfile, SystemSetting
from ..services import accounts


def too_many(key, limit=10, seconds=600):
    """จำกัดการลองผิดต่อช่วงเวลา"""
    cache.add(key, 0, seconds)
    return cache.incr(key) > limit


def home(request):
    return render(request, "dblearn/home.html", {"lessons": Lesson.objects.filter(published=True)})


def course(request):
    return render(request, "dblearn/course.html", {
        "course": Course.objects.first(), "lessons": Lesson.objects.filter(published=True)})


def privacy(request):
    return render(request, "dblearn/privacy.html")


def guide(request):
    return render(request, "dblearn/guide.html")


class Login(auth_views.LoginView):
    template_name = "dblearn/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        name = request.POST.get("username", "")[:150].lower()
        if too_many(f"login:{request.META.get('REMOTE_ADDR')}:{name}".replace(" ", "_")):
            messages.error(request, "ลองเข้าสู่ระบบหลายครั้งเกินไป รอ 10 นาทีแล้วลองใหม่")
            return redirect("login")
        return super().post(request, *args, **kwargs)


def register(request):
    if not SystemSetting.load().registration_enabled:
        return render(request, "dblearn/notice.html", {
            "title": "ยังไม่เปิดรับสมัคร", "text": "ติดต่อครูผู้สอนเพื่อรับบัญชี"})
    if not ClassRoom.objects.exists():
        return render(request, "dblearn/notice.html", {
            "title": "ยังสมัครไม่ได้ เพราะยังไม่มีห้องเรียน",
            "text": "แจ้งครูผู้สอนให้เพิ่มห้องเรียนก่อน แล้วกลับมาสมัครที่หน้านี้อีกครั้ง"})
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            user = CustomUser.objects.create_user(
                d["student_code"], d["email"], d["password"], prefix=d["prefix"], first_name=d["first_name"],
                last_name=d["last_name"], role=Role.STUDENT, status=AccountStatus.PENDING)
            StudentProfile.objects.create(user=user, student_code=d["student_code"], classroom=d["classroom"])
        accounts.send_verification(request, user)
        login(request, user)
        return redirect("pending")
    return render(request, "dblearn/register.html", {"form": form})


@login_required
def pending(request):
    user = request.user
    if user.status == AccountStatus.ACTIVE:
        return redirect("dashboard")
    student = getattr(user, "student_profile", None)
    form = None
    if user.status == AccountStatus.RETURNED and student:
        initial = {"prefix": user.prefix, "first_name": user.first_name, "last_name": user.last_name,
                   "student_code": student.student_code, "classroom": student.classroom}
        form = ProfileFields(request.POST or None, initial=initial)
        if request.method == "POST" and form.is_valid():
            d = form.cleaned_data
            taken = StudentProfile.objects.filter(student_code=d["student_code"]).exclude(pk=student.pk).exists()
            if taken or CustomUser.objects.filter(username__iexact=d["student_code"]).exclude(pk=user.pk).exists():
                form.add_error("student_code", "รหัสนี้มีบัญชีแล้ว แจ้งครูเพื่อกู้บัญชีเดิม")
            else:
                user.username = d["student_code"]
                user.prefix, user.first_name, user.last_name = d["prefix"], d["first_name"], d["last_name"]
                user.status, user.review_note = AccountStatus.PENDING, ""
                user.save()
                student.student_code, student.classroom = d["student_code"], d["classroom"]
                student.save()
                messages.success(request, "ส่งข้อมูลให้ครูตรวจอีกครั้งแล้ว")
                return redirect("pending")
    return render(request, "dblearn/pending.html", {"form": form, "profile": student})


def verify_email(request, token):
    ok = accounts.verify_email(token)
    return render(request, "dblearn/notice.html", {
        "title": "ยืนยันอีเมลแล้ว" if ok else "ลิงก์ใช้ไม่ได้",
        "text": "ใช้อีเมลนี้ตั้งรหัสผ่านใหม่ได้เมื่อลืม" if ok else
        "ลิงก์หมดอายุหรือไม่ถูกต้อง เข้าสู่ระบบแล้วขอลิงก์ใหม่ที่หน้า “บัญชีของฉัน”"})


class Forgot(auth_views.PasswordResetView):
    template_name = "dblearn/forgot.html"
    form_class = VerifiedResetForm
    email_template_name = "dblearn/email_reset.txt"
    subject_template_name = "dblearn/email_reset_subject.txt"
    success_url = reverse_lazy("forgot_sent")

    def form_valid(self, form):
        if too_many(f"forgot:{self.request.META.get('REMOTE_ADDR')}", 30):
            messages.error(self.request, "ขอลิงก์หลายครั้งเกินไป รอ 10 นาทีแล้วลองใหม่")
            return redirect("forgot")
        try:
            return super().form_valid(form)
        except OSError:
            messages.error(self.request, "ระบบส่งอีเมลไม่ได้ในขณะนี้ ให้ติดต่อครูเพื่อขอรหัสกู้บัญชี")
            return redirect("forgot")


def forgot_sent(request):
    return render(request, "dblearn/notice.html", {
        "title": "ตรวจอีเมลของคุณ",
        "text": "ถ้าอีเมลนี้ยืนยันไว้กับบัญชี ระบบส่งลิงก์ตั้งรหัสผ่านใหม่แล้ว ลิงก์ใช้ได้ครั้งเดียวภายใน 15 นาที "
                "ถ้าไม่ได้รับ ให้ติดต่อครูเป็นการส่วนตัวเพื่อขอรหัสกู้บัญชี"})


class ResetConfirm(auth_views.PasswordResetConfirmView):
    template_name = "dblearn/reset_confirm.html"
    form_class = NewPasswordForm
    success_url = reverse_lazy("login")

    def form_valid(self, form):
        messages.success(self.request, "ตั้งรหัสผ่านใหม่แล้ว เข้าสู่ระบบได้เลย")
        return super().form_valid(form)


def redeem(request):
    """เปิดใช้บัญชีหรือกู้บัญชีด้วยรหัสใช้ครั้งเดียว ขั้นที่ 1"""
    form = RedeemForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if too_many(f"redeem:{request.META.get('REMOTE_ADDR')}", 100):
            form.add_error(None, "ลองหลายครั้งเกินไป รอ 10 นาทีแล้วลองใหม่")
        else:
            code = accounts.redeem(form.cleaned_data["student_code"], form.cleaned_data["code"])
            if code:
                request.session["redeem"] = code.pk
                return redirect("redeem_password")
            form.add_error(None, "รหัสไม่ถูกต้อง หมดอายุ หรือใช้ไปแล้ว ขอรหัสใหม่จากครู")
    return render(request, "dblearn/redeem.html", {"form": form})


def redeem_password(request):
    from ..models import AccountCode
    code = AccountCode.objects.filter(pk=request.session.get("redeem"), used_at=None,
                                      expires_at__gt=timezone.now()).select_related("user").first()
    if not code:
        return redirect("redeem")
    form = NewPasswordForm(code.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if not AccountCode.objects.filter(pk=code.pk, used_at=None).update(used_at=timezone.now()):
                return redirect("redeem")
            form.save()
        request.session.pop("redeem", None)
        login(request, code.user)
        messages.success(request, "ตั้งรหัสผ่านแล้ว")
        return redirect("dashboard")
    return render(request, "dblearn/reset_confirm.html", {"form": form, "validlink": True})


@login_required
def account(request):
    """แก้โปรไฟล์ตนเอง: อีเมลและรหัสผ่าน ส่วนชื่อและห้องให้ครูหรือผู้ดูแลแก้"""
    user = request.user
    email_form = EmailForm(instance=user)
    password_form = ChangePasswordForm(user)
    if request.method == "POST":
        if request.POST.get("what") == "password":
            password_form = ChangePasswordForm(user, request.POST)
            if password_form.is_valid():
                password_form.save()
                auth_views.update_session_auth_hash(request, user)
                messages.success(request, "เปลี่ยนรหัสผ่านแล้ว")
                return redirect("account")
        else:
            old = user.email
            email_form = EmailForm(request.POST, instance=user)
            if email_form.is_valid():
                user = email_form.save(commit=False)
                if user.email != old:
                    user.email_verified = False
                user.save()
                if user.email and not user.email_verified:
                    sent = accounts.send_verification(request, user)
                    (messages.success if sent else messages.error)(
                        request, "ส่งลิงก์ยืนยันไปที่อีเมลแล้ว" if sent else "บันทึกแล้ว แต่ส่งอีเมลยืนยันไม่ได้")
                return redirect("account")
    return render(request, "dblearn/account.html", {"email_form": email_form, "password_form": password_form})


@login_required
def dashboard(request):
    if request.role is None:
        return redirect("pending")
    return redirect({Role.STUDENT: "learn", Role.TEACHER: "teacher", Role.RESEARCHER: "research",
                     Role.ADMIN: "sysadmin"}[request.role])


@login_required
@require_POST
def switch_role(request):
    role = request.POST.get("role")
    if role in request.user.roles:
        request.session["role"] = role
    return HttpResponseRedirect(reverse("dashboard"))
