"""聯絡簿草稿 / 正式發布分離：自動暫存不可見，只有發送才對家長公開。"""

import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import (
    ClassAttendance,
    CommunicationCourseSession,
    CommunicationSessionStudent,
    Course,
    Enrollment,
    Student,
)
from app.routers.admin import (
    _build_session_response,
    create_session,
    update_session,
)
from app.schemas.communication_session import (
    SessionCreateRequest,
    SessionUpdateRequest,
    StudentSessionData,
)
from app.services import communication_service
from app.services.attendance_service import TAIPEI_TZ


class CommunicationPublishTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        database_path = Path(self.directory) / "comm_publish.db"
        self.engine = create_async_engine(
            f"sqlite+aiosqlite:///{database_path.as_posix()}"
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.day = datetime.now(TAIPEI_TZ).date() - timedelta(days=3)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def seed(self):
        async with self.sessions() as db:
            student = Student(
                student_name="kid",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="parent",
                phone="0912345678",
                card_number="A1111111",
                followup_status="在籍",
            )
            course = Course(
                name="math",
                category="subject",
                subject="math",
                days_of_week=str(self.day.isoweekday()),
                start_date=self.day - timedelta(days=30),
                end_date=self.day + timedelta(days=30),
                start_time="1830",
                end_time="1930",
                is_active=True,
                is_teaching=True,
            )
            db.add_all([student, course])
            await db.flush()
            db.add(Enrollment(
                student_id=student.id,
                course_id=course.id,
                enrolled_at=datetime.combine(
                    self.day - timedelta(days=30), datetime.min.time()
                ),
            ))
            await db.commit()
            return student.id, course.id

    async def test_draft_hidden_publish_visible_then_edits_hidden(self):
        student_id, course_id = await self.seed()
        async with self.sessions() as db:
            created = await create_session(
                SessionCreateRequest(
                    course_id=course_id,
                    entry_date=self.day,
                    class_progress="草稿課程進度",
                    students=[StudentSessionData(
                        student_id=student_id,
                        progress="草稿進度",
                    )],
                    publish=False,
                ),
                db=db,
                current_user=None,
            )
            self.assertFalse(created.is_published)
            self.assertEqual(created.class_progress, "草稿課程進度")
            self.assertEqual(created.students[0].progress, "草稿進度")

        async with self.sessions() as db:
            self.assertEqual(
                await communication_service.get_session_entries(db, student_id), []
            )

        async with self.sessions() as db:
            published = await update_session(
                created.id,
                SessionUpdateRequest(
                    entry_date=self.day,
                    class_progress="正式課程進度",
                    students=[StudentSessionData(
                        student_id=student_id,
                        progress="正式進度",
                    )],
                    publish=True,
                ),
                db=db,
                current_user=None,
            )
            self.assertTrue(published.is_published)

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["class_progress"], "正式課程進度")
            self.assertEqual(entries[0]["progress"], "正式進度")

        async with self.sessions() as db:
            await update_session(
                created.id,
                SessionUpdateRequest(
                    entry_date=self.day,
                    class_progress="未發送編輯",
                    students=[StudentSessionData(
                        student_id=student_id,
                        progress="未發送學生進度",
                    )],
                    publish=False,
                ),
                db=db,
                current_user=None,
            )

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(entries[0]["class_progress"], "正式課程進度")
            self.assertEqual(entries[0]["progress"], "正式進度")
            admin_view = await _build_session_response(db, created.id)
            self.assertEqual(admin_view.class_progress, "未發送編輯")
            self.assertEqual(admin_view.students[0].progress, "未發送學生進度")

    async def test_punch_session_keeps_punch_time_but_hides_draft_fields(self):
        student_id, course_id = await self.seed()
        async with self.sessions() as db:
            session = CommunicationCourseSession(
                course_id=course_id,
                entry_date=self.day,
                punch_generated=True,
                is_published=True,
            )
            db.add(session)
            await db.flush()
            db.add(CommunicationSessionStudent(
                session_id=session.id, student_id=student_id
            ))
            db.add(ClassAttendance(
                student_id=student_id,
                course_id=course_id,
                attendance_date=self.day,
                session_type="regular",
                session_ref=0,
                status="present",
                first_punch=datetime.combine(self.day, datetime.min.time())
                .replace(hour=18, minute=5, tzinfo=TAIPEI_TZ),
                last_punch=datetime.combine(self.day, datetime.min.time())
                .replace(hour=20, minute=10, tzinfo=TAIPEI_TZ),
            ))
            await db.commit()
            session_id = session.id

        async with self.sessions() as db:
            await update_session(
                session_id,
                SessionUpdateRequest(
                    entry_date=self.day,
                    class_progress="老師尚未發送",
                    students=[StudentSessionData(
                        student_id=student_id,
                        progress="老師尚未發送進度",
                        notes="內部備註",
                    )],
                    publish=False,
                ),
                db=db,
                current_user=None,
            )

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["arrival_time"], "18:05")
            self.assertEqual(entries[0]["departure_time"], "20:10")
            self.assertIsNone(entries[0]["class_progress"])
            self.assertIsNone(entries[0]["progress"])
            self.assertIsNone(entries[0]["notes"])

        async with self.sessions() as db:
            await update_session(
                session_id,
                SessionUpdateRequest(
                    entry_date=self.day,
                    class_progress="老師已發送",
                    students=[StudentSessionData(
                        student_id=student_id,
                        progress="老師已發送進度",
                    )],
                    publish=True,
                ),
                db=db,
                current_user=None,
            )

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(entries[0]["class_progress"], "老師已發送")
            self.assertEqual(entries[0]["progress"], "老師已發送進度")


if __name__ == "__main__":
    unittest.main()
