"""สำรองและกู้คืนฐานข้อมูล SQLite พร้อมไฟล์ที่อัปโหลด"""
import re
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

NAME = re.compile(r"^(backup|before-restore)-\d{8}-\d{6}\.zip$")


def listing():
    root = settings.BACKUP_ROOT
    return sorted((p for p in root.glob("*.zip") if NAME.match(p.name)), key=lambda p: p.stat().st_mtime,
                  reverse=True) if root.exists() else []


def path_of(name):
    path = settings.BACKUP_ROOT / name
    if not NAME.match(name) or not path.exists():
        raise ValueError("ไม่พบไฟล์สำรอง")
    return path


def create(prefix="backup"):
    settings.BACKUP_ROOT.mkdir(exist_ok=True)
    target = settings.BACKUP_ROOT / f"{prefix}-{timezone.localtime():%Y%m%d-%H%M%S}.zip"
    connection.ensure_connection()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "db.sqlite3"
        out = sqlite3.connect(copy)
        connection.connection.backup(out)
        out.close()
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(copy, "db.sqlite3")
            media = Path(settings.MEDIA_ROOT)
            for file in media.rglob("*") if media.exists() else []:
                if file.is_file():
                    archive.write(file, "media/" + file.relative_to(media).as_posix())
    return target


def _check(db_path):
    source = sqlite3.connect(db_path)
    try:
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("ไฟล์ฐานข้อมูลเสียหาย")
        applied = {r[0] for r in source.execute("SELECT name FROM django_migrations WHERE app='appdblearn'")}
        if "0003_learning_system" not in applied:
            raise ValueError("ไฟล์สำรองไม่ได้มาจากระบบรุ่นนี้")
        admins = source.execute("SELECT count(*) FROM appdblearn_customuser WHERE is_active=1 AND "
                                "(role='admin' OR also_admin=1)").fetchone()[0]
        if not admins:
            raise ValueError("ไฟล์สำรองไม่มีบัญชีผู้ดูแลระบบ")
    except sqlite3.DatabaseError:
        raise ValueError("ไฟล์ฐานข้อมูลในชุดสำรองเปิดไม่ได้")
    finally:
        source.close()


def restore(archive_file):
    """กู้คืนทั้งชุด โดยสำรองสถานะปัจจุบันไว้ก่อนเสมอ คืนพาธของชุดที่สำรองไว้"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            with zipfile.ZipFile(archive_file) as archive:
                names = archive.namelist()
                if "db.sqlite3" not in names:
                    raise ValueError("ไม่พบ db.sqlite3 ในไฟล์สำรอง")
                for name in names:
                    parts = Path(name).parts
                    if name.startswith("/") or ".." in parts or not (name == "db.sqlite3" or parts[0] == "media"):
                        raise ValueError("โครงสร้างไฟล์สำรองไม่ถูกต้อง")
                archive.extractall(tmp)
        except zipfile.BadZipFile:
            raise ValueError("ไฟล์นี้ไม่ใช่ชุดสำรอง .zip")
        _check(tmp / "db.sqlite3")
        safety = create("before-restore")
        connection.ensure_connection()
        source = sqlite3.connect(tmp / "db.sqlite3")
        try:
            source.backup(connection.connection)
        finally:
            source.close()
        media = Path(settings.MEDIA_ROOT)
        if media.exists():
            shutil.rmtree(media)
        if (tmp / "media").exists():
            shutil.copytree(tmp / "media", media)
        call_command("migrate", verbosity=0, interactive=False)
    return safety
