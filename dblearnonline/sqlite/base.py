"""SQLite ที่จองคิวเขียนตั้งแต่เริ่มธุรกรรม

ค่าเดิมของ SQLite จองตอนเขียนครั้งแรก ถ้ามีคนอื่นเขียนแทรกหลังเราอ่าน จะขึ้น "database is locked" ทันทีโดยไม่รอ
ซึ่งเกิดได้เมื่อทั้งห้องกดเริ่มสอบหรือส่งงานพร้อมกัน
"""
from django.db.backends.sqlite3 import base


class DatabaseWrapper(base.DatabaseWrapper):
    def _start_transaction_under_autocommit(self):
        self.cursor().execute("BEGIN IMMEDIATE")
