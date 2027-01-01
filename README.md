# DB Learning Online

ระบบบทเรียนออนไลน์วิชาโปรแกรมฐานข้อมูล (21910-2012) ระดับ ปวช. 2 วิทยาลัยเทคนิคระยอง ครอบคลุม 3 หน่วย พร้อมแชทบอท DB Buddy

- ติดตั้งและเริ่มใช้งาน: [SETUP.md](SETUP.md)
- ทดสอบระบบ: `python manage.py test`

| ส่วน | ที่อยู่ |
|---|---|
| กติกาการเรียน สอบ ให้คะแนน รายงาน แชทบอท | `appdblearn/services/` |
| หน้าจอตามบทบาท | `appdblearn/views/` และ `appdblearn/templates/dblearn/` |
| เนื้อหาและข้อสอบตั้งต้น | `appdblearn/seed/` |
| โครงสร้างข้อมูล | `appdblearn/models.py` |

ใช้ Django 4.2, SQLite และ Python 3.9 ขึ้นไป
