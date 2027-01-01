from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _sqlite_wal(sender, connection, **kwargs):
    """ให้อ่านและเขียนพร้อมกันได้ขณะทั้งห้องกำลังสอบ"""
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL")


class AppdblearnConfig(AppConfig):
    name = "appdblearn"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        connection_created.connect(_sqlite_wal, dispatch_uid="sqlite_wal")
