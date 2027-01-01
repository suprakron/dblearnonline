"""บทบาทที่กำลังใช้งาน (หนึ่งบัญชีมีได้หลายบทบาท แต่ใช้สิทธิ์ได้ทีละบทบาท)"""
from django.conf import settings
from django.core.cache import cache

from .models import AccountStatus, Lesson, ResearchGroup, Role, SystemSetting, TeacherQuestion


class RoleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        request.role = None
        request.student = None
        if user.is_authenticated and user.status == AccountStatus.ACTIVE:
            role = request.session.get("role")
            request.role = role if role in user.roles else user.roles[0]
            if request.role == Role.STUDENT:
                request.student = getattr(user, "student_profile", None)
            if cache.add("daily-purge", 1, 86400):
                from .services.retention import purge_chat
                purge_chat()
        response = self.get_response(request)
        if user.is_authenticated and not request.path.startswith("/static/"):
            # หน้าที่มีข้อมูลนักเรียนต้องไม่ค้างในเครื่องที่ใช้ร่วมกัน
            response.setdefault("Cache-Control", "no-store, private")
        return response


def site_context(request):
    role = getattr(request, "role", None)
    ctx = {"role": role, "student": getattr(request, "student", None), "conf": SystemSetting.load(),
           "max_mb": settings.MAX_UPLOAD_MB}
    if role:
        ctx["my_roles"] = [(r, Role(r).label) for r in request.user.roles]
        ctx["role_label"] = Role(role).label
    if role == Role.TEACHER:
        ctx["open_questions"] = TeacherQuestion.objects.filter(
            student__classroom__teacher=request.user, replied_at=None).count()
    if role == Role.RESEARCHER:
        ctx["research_groups"] = [g for g in ResearchGroup.choices if g[0] != ResearchGroup.NONE]
    if ctx["student"]:
        ctx["menu_lessons"] = Lesson.objects.filter(published=True)
        from .services.access import chat_state
        ctx["chat"] = chat_state(ctx["student"])
        ctx["unread_replies"] = ctx["student"].teacher_questions.exclude(replied_at=None).filter(seen=False).count()
    return ctx
