from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, PasswordResetForm, SetPasswordForm
from django.contrib.auth.password_validation import password_validators_help_texts, validate_password

from .models import (ClassRoom, Course, CustomUser, KnowledgeItem, Lesson, LessonFile, LessonPage, Role,
                     SkillTask, StudentProfile, SystemSetting, TeacherQuestion)
from .services import content


class LoginForm(AuthenticationForm):
    """บัญชีที่รออนุมัติเข้าสู่ระบบได้ แต่เห็นเฉพาะหน้าสถานะ"""
    username = forms.CharField(label="รหัสนักเรียนหรือชื่อผู้ใช้",
                               widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username"}))
    error_messages = {"invalid_login": "รหัสผู้ใช้หรือรหัสผ่านไม่ถูกต้อง", "inactive": "บัญชีนี้ถูกปิดใช้งาน"}

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.status == "suspended":
            raise forms.ValidationError("บัญชีนี้ถูกระงับ ติดต่อครูผู้สอน")


class ProfileFields(forms.Form):
    prefix = forms.ChoiceField(label="คำนำหน้า", choices=[(p, p) for p in ("นาย", "นางสาว", "นาง")])
    first_name = forms.CharField(label="ชื่อ", max_length=150)
    last_name = forms.CharField(label="นามสกุล", max_length=150)
    student_code = forms.RegexField(r"^[\w-]{3,30}$", label="รหัสนักเรียน",
                                    error_messages={"invalid": "ใช้ตัวเลข ตัวอักษร หรือขีดเท่านั้น"})
    classroom = forms.ModelChoiceField(ClassRoom.objects.all(), label="ห้องเรียน", empty_label="เลือกห้อง")


class RegisterForm(ProfileFields):
    email = forms.EmailField(label="อีเมล", help_text="ใช้ตั้งรหัสผ่านใหม่เมื่อลืม")
    password = forms.CharField(label="รหัสผ่าน", help_text="อย่างน้อย 8 ตัวอักษร และไม่เป็นตัวเลขล้วน",
                               widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password2 = forms.CharField(label="พิมพ์รหัสผ่านอีกครั้ง",
                                widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def clean_student_code(self):
        code = self.cleaned_data["student_code"].strip()
        if (StudentProfile.objects.filter(student_code=code).exists()
                or CustomUser.objects.filter(username__iexact=code).exists()):
            raise forms.ValidationError(
                "รหัสนี้มีบัญชีแล้ว ให้กด “ลืมรหัสผ่าน” หรือแจ้งครูเพื่อกู้บัญชีเดิม คะแนนจะได้อยู่ที่เดียวกัน")
        return code

    def clean(self):
        data = super().clean()
        if data.get("password"):
            user = CustomUser(username=data.get("student_code", ""), first_name=data.get("first_name", ""),
                              last_name=data.get("last_name", ""), email=data.get("email", ""))
            try:
                validate_password(data["password"], user)
            except forms.ValidationError as error:
                self.add_error("password", error)
            if data["password"] != data.get("password2"):
                self.add_error("password2", "รหัสผ่านสองช่องไม่ตรงกัน")
        return data


class VerifiedResetForm(PasswordResetForm):
    email = forms.EmailField(label="อีเมลที่ยืนยันไว้")

    def get_users(self, email):
        return (u for u in super().get_users(email) if u.email_verified)


class RedeemForm(forms.Form):
    student_code = forms.CharField(label="รหัสนักเรียน", max_length=30)
    code = forms.CharField(label="รหัสใช้ครั้งเดียว", max_length=20,
                           widget=forms.TextInput(attrs={"placeholder": "XXXX-XXXX-XXXX", "autocomplete": "off"}))


class EmailForm(forms.ModelForm):
    class Meta:
        model = CustomUser
        fields = ["email"]
        labels = {"email": "อีเมล"}


class NewPasswordForm(SetPasswordForm):
    error_messages = {"password_mismatch": "รหัสผ่านสองช่องไม่ตรงกัน"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # คำแนะนำมาจากตัวตรวจเพียงข้อเดียว จึงแสดงเป็นข้อความแทนรายการ
        self.fields["new_password1"].help_text = password_validators_help_texts()[0]


class ChangePasswordForm(NewPasswordForm, PasswordChangeForm):
    error_messages = {**PasswordChangeForm.error_messages, **NewPasswordForm.error_messages}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].widget.attrs.pop("autofocus", None)


class ContactForm(forms.ModelForm):
    class Meta:
        model = TeacherQuestion
        fields = ["lesson", "step", "error_text", "message"]
        labels = {"lesson": "หน่วย"}
        widgets = {"error_text": forms.Textarea(attrs={"rows": 3}), "message": forms.Textarea(attrs={"rows": 4}),
                   "step": forms.TextInput(attrs={"placeholder": "เช่น ลากเส้นเชื่อม CustomerID แล้วกด Create"})}


class DateTimeLocal(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%dT%H:%M", **kwargs)


class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["course_name", "course_description", "course_objective"]


class LessonForm(forms.ModelForm):
    class Meta:
        model = Lesson
        fields = ["lesson_title", "outcome", "completion_criteria", "study_duration", "published",
                  "worksheet_title", "worksheet_body", "worksheet_ext"]
        widgets = {"outcome": forms.Textarea(attrs={"rows": 3}),
                   "completion_criteria": forms.Textarea(attrs={"rows": 2}),
                   "worksheet_body": forms.Textarea(attrs={"rows": 12})}

    def clean_worksheet_ext(self):
        exts = [e.strip().lower() for e in self.cleaned_data["worksheet_ext"].split(",") if e.strip()]
        if not exts or any(e not in (".pdf", ".docx", ".accdb") for e in exts):
            raise forms.ValidationError("ใช้ได้เฉพาะ .pdf, .docx, .accdb")
        return ",".join(exts)


class LessonFileForm(forms.ModelForm):
    class Meta:
        model = LessonFile
        fields = ["file_name", "file"]

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > 50 * 1024 * 1024:
            raise forms.ValidationError("ไฟล์ใหญ่เกิน 50 MB")
        return file


class PageForm(forms.ModelForm):
    class Meta:
        model = LessonPage
        fields = ["title", "kind", "body", "image", "video_url", "items", "hint", "explanation", "review_page"]
        widgets = {"body": forms.Textarea(attrs={"rows": 16}), "items": forms.Textarea(attrs={"rows": 7}),
                   "hint": forms.Textarea(attrs={"rows": 2}), "explanation": forms.Textarea(attrs={"rows": 3})}
        help_texts = {
            "items": "เลือกตอบ: บรรทัดละตัวเลือก ใส่ * หน้าข้อถูก / จับคู่: ซ้าย = ขวา / ลากวาง: รายการ => กลุ่ม / "
                     "ฝึกปฏิบัติ: บรรทัดละขั้นตอน"}

    def __init__(self, *args, lesson=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["review_page"].queryset = LessonPage.objects.filter(
            lesson=lesson, kind__in=["content", "slides", "video"])

    def clean(self):
        data = super().clean()
        page = LessonPage(kind=data.get("kind"), items=data.get("items", ""))
        if page.is_activity:
            try:
                content.parse_activity(page)
            except ValueError as error:
                self.add_error("items", str(error))
        if data.get("kind") == "video" and not content.youtube_id(data.get("video_url")):
            self.add_error("video_url", "ใส่ลิงก์วิดีโอ YouTube ที่ถูกต้อง")
        return data


class QuestionForm(forms.Form):
    question_text = forms.CharField(label="คำถาม", widget=forms.Textarea(attrs={"rows": 3}))
    question_image = forms.ImageField(label="ภาพประกอบ", required=False)
    c0 = forms.CharField(label="ตัวเลือก ก")
    c1 = forms.CharField(label="ตัวเลือก ข")
    c2 = forms.CharField(label="ตัวเลือก ค")
    c3 = forms.CharField(label="ตัวเลือก ง")
    correct = forms.ChoiceField(label="ข้อที่ถูก", choices=[("0", "ก"), ("1", "ข"), ("2", "ค"), ("3", "ง")])


class KnowledgeForm(forms.ModelForm):
    class Meta:
        model = KnowledgeItem
        fields = ["source", "lesson", "question", "answer"]
        widgets = {"answer": forms.Textarea(attrs={"rows": 7})}


class SkillTaskForm(forms.ModelForm):
    class Meta:
        model = SkillTask
        fields = ["title", "body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 18})}


class StaffForm(forms.ModelForm):
    """ผู้ดูแลระบบจัดการบัญชีครู ผู้วิจัย และผู้ดูแล"""
    class Meta:
        model = CustomUser
        fields = ["username", "prefix", "first_name", "last_name", "email", "role", "also_researcher",
                  "also_admin", "status"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["role"].choices = [c for c in Role.choices if c[0] != Role.STUDENT]
        self.fields["first_name"].required = True
        name = self.fields["username"]
        name.help_text = "ใช้สำหรับเข้าสู่ระบบ พิมพ์เป็นภาษาอังกฤษหรือตัวเลข ไม่เว้นวรรค เช่น kru_somchai"
        name.error_messages.update(
            invalid="ชื่อผู้ใช้ต้องเป็นภาษาอังกฤษหรือตัวเลข และไม่เว้นวรรค เช่น kru_somchai (ชื่อภาษาไทยให้ใส่ในช่อง “ชื่อ”)",
            unique="มีคนใช้ชื่อผู้ใช้นี้แล้ว ลองชื่ออื่น เช่น เติมตัวเลขต่อท้าย")


class NewStaffForm(StaffForm):
    password = forms.CharField(label="รหัสผ่านเริ่มต้น", widget=forms.PasswordInput, validators=[validate_password])


class StudentAdminForm(forms.ModelForm):
    classroom = forms.ModelChoiceField(ClassRoom.objects.all(), label="ห้องเรียน")

    class Meta:
        model = CustomUser
        fields = ["prefix", "first_name", "last_name", "email", "status"]


class RoomForm(forms.ModelForm):
    class Meta:
        model = ClassRoom
        fields = ["name", "term", "teacher", "research_group"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["teacher"].queryset = CustomUser.objects.filter(role=Role.TEACHER)


class ChatSettingForm(forms.ModelForm):
    class Meta:
        model = SystemSetting
        fields = ["chatbot_enabled", "chatbot_model", "chatbot_daily_limit", "registration_enabled",
                  "line_group_url"]


class RetentionForm(forms.ModelForm):
    class Meta:
        model = SystemSetting
        fields = ["project_end_date", "data_retention_days", "chat_retention_days", "research_chat_enabled"]
        widgets = {"project_end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
