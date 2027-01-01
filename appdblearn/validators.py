"""ตรวจรหัสผ่านด้วยกฎเดิมของ Django แต่แจ้งเป็นภาษาไทย (Django ยังไม่มีคำแปล)"""
from django.contrib.auth import password_validation as base
from django.core.exceptions import ValidationError

RULES = [
    (base.MinimumLengthValidator, "รหัสผ่านต้องมีอย่างน้อย 8 ตัวอักษร"),
    (base.NumericPasswordValidator, "รหัสผ่านต้องไม่เป็นตัวเลขล้วน"),
    (base.CommonPasswordValidator, "รหัสผ่านนี้เดาง่ายเกินไป"),
    (base.UserAttributeSimilarityValidator, "รหัสผ่านคล้ายชื่อ รหัส หรืออีเมลเกินไป"),
]


class ThaiPasswordValidator:
    def __init__(self):
        self.rules = [(rule(), message) for rule, message in RULES]

    def validate(self, password, user=None):
        for rule, message in self.rules:
            try:
                rule.validate(password, user)
            except ValidationError:
                raise ValidationError(message)

    def get_help_text(self):
        return "อย่างน้อย 8 ตัวอักษร ไม่เป็นตัวเลขล้วน และไม่ใช้ชื่อหรือรหัสของตนเอง"
