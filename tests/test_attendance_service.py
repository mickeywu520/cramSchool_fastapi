import shutil
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import (
    AttendanceDaily,
    Branch,
    ClassAttendance,
    CommunicationCourseSession,
    CommunicationSessionStudent,
    Course,
    Enrollment,
    LeaveApplication,
    MakeupClass,
    PunchRawEvent,
    Student,
)
from app.schemas.punch import GcpPunchEvent
from app.services.attendance_service import (
    TAIPEI_TZ,
    create_manual_punch,
    delete_manual_punch,
    get_attendance_overview,
    get_class_attendance,
    get_daily_events,
    ingest_events,
    stored_card_candidates,
)
from app.utils.exceptions import ValidationException
from app.services.communication_service import get_session_entries


def _hhmm(dt):
    """datetime → 'HH:MM'（台北時區；naive 視為台北）。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TAIPEI_TZ)
    return dt.astimezone(TAIPEI_TZ).strftime("%H:%M")


class AttendanceServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        database_path = Path(self.directory) / "attendance.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.day = datetime.now(TAIPEI_TZ).date() - timedelta(days=14)
        self.weekday = str(self.day.isoweekday())
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    def student(self, name, card):
        return Student(
            student_name=name,
            gender="M",
            birth_date=date(2010, 1, 1),
            school="school",
            grade="5",
            parent_name="parent",
            phone="0912345678",
            card_number=card,
            followup_status="\u5728\u7c4d",
        )

    def enrollment(self, student_id, course_id):
        """選課加入日需早於測試課程日，否則聯絡簿會依加入日隱藏舊紀錄。"""
        return Enrollment(
            student_id=student_id,
            course_id=course_id,
            enrolled_at=datetime.combine(self.day - timedelta(days=30), time.min),
        )

    def course(self, name, start_time, end_time):
        return Course(
            name=name,
            category="subject",
            subject="math",
            days_of_week=self.weekday,
            start_date=self.day - timedelta(days=30),
            end_date=self.day + timedelta(days=30),
            start_time=start_time,
            end_time=end_time,
            is_active=True,
            is_teaching=True,
        )

    def event(self, event_id, at, card, code="M11", include_hi_lo=False):
        payload = {"uid_hex": "00000000" + card, "uid_decimal": int(card, 16)}
        if include_hi_lo:
            payload["card_number_hi"] = int(card[:4], 16)
            payload["card_number_lo"] = int(card[4:], 16)
        return GcpPunchEvent(
            event_id=event_id,
            occurred_at=at,
            received_at=at,
            event={"function_code": 11, "event_code": code},
            card=payload,
            device={"node_id": 1, "ip": "127.0.0.1"},
        )

    async def seed(self):
        async with self.sessions() as db:
            first = self.student("first", "A1111111")
            second = self.student("second", "A2222222")
            third = self.student("third", "A3333333")
            first_course = self.course("first", "1830", "1930")
            second_course = self.course("second", "1930", "2030")
            db.add_all([first, second, third, first_course, second_course])
            await db.flush()
            db.add_all(
                [
                    self.enrollment(first.id, first_course.id),
                    self.enrollment(first.id, second_course.id),
                    self.enrollment(second.id, first_course.id),
                    self.enrollment(third.id, first_course.id),
                ]
            )
            await db.commit()
            return first.id, second.id, third.id, first_course.id, second_course.id

    async def test_m03_is_attendance_and_idempotent(self):
        first_id, _, _, course_id, _ = await self.seed()
        event = self.event(
            "m03",
            f"{self.day.isoformat()}T18:00:00+08:00",
            "A1111111",
            code="M03",
        )
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["attendance_status"], "on_time")
            self.assertEqual(results[0]["course_id"], course_id)
            class_id = results[0]["class_attendance_id"]
            raw = (
                await db.execute(select(PunchRawEvent).where(PunchRawEvent.event_id == "m03"))
            ).scalar_one()
            daily = (
                await db.execute(
                    select(AttendanceDaily).where(AttendanceDaily.student_id == first_id)
                )
            ).scalar_one()
            self.assertEqual(raw.class_attendance_id, class_id)
            self.assertEqual(daily.punch_count, 1)
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["status"], "duplicate")
            self.assertFalse(results[0]["stored"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(PunchRawEvent)), 1)

    async def test_classroom_from_punch_protocol_is_stored(self):
        await self.seed()
        device_room = self.event(
            "room-device", f"{self.day.isoformat()}T18:00:00+08:00", "A1111111"
        )
        device_room.device.classroom = "A教室"
        top_room = self.event(
            "room-top", f"{self.day.isoformat()}T18:05:00+08:00", "A1111111"
        )
        top_room.classroom = "B教室"
        async with self.sessions() as db:
            await ingest_events(db, [device_room, top_room])
            await db.commit()
            rows = await get_daily_events(db, self.day)
            self.assertEqual([r["classroom"] for r in rows], ["A教室", "B教室"])
            self.assertEqual(rows[0]["student_name"], "first")

    async def test_overview_groups_by_course_branch(self):
        first_id, second_id, _, course_a, course_b = await self.seed()
        async with self.sessions() as db:
            branch = Branch(name="南工教室")
            db.add(branch)
            await db.flush()
            course = await db.get(Course, course_a)
            course.branch_id = branch.id
            await db.commit()
            await ingest_events(db, [
                self.event("ov1", f"{self.day.isoformat()}T18:05:00+08:00", "A1111111"),
            ])
            await db.commit()
            overview = await get_attendance_overview(db, self.day)
        self.assertEqual(
            [g["branch"] for g in overview], ["南工教室", "未設定分校", "其他類別"]
        )
        courses = {c["course_id"]: c for c in overview[0]["courses"]}
        self.assertEqual(courses[course_a]["start_time"], "18:30")
        students = {s["student_id"]: s for s in courses[course_a]["students"]}
        self.assertEqual(students[first_id]["punch_count"], 1)
        self.assertEqual(students[first_id]["first_punch"], "18:05")
        self.assertEqual(students[second_id]["punch_count"], 0)
        self.assertIsNone(students[second_id]["first_punch"])
        self.assertEqual(overview[1]["courses"][0]["course_id"], course_b)

    async def test_overview_includes_course_without_students(self):
        await self.seed()
        async with self.sessions() as db:
            empty = self.course("empty", "2030", "2130")
            stopped = self.course("stopped", "2200", "2300")
            stopped.is_active = False
            db.add_all([empty, stopped])
            await db.commit()

            overview = await get_attendance_overview(db, self.day)

        courses = {c["course_id"]: c for g in overview for c in g["courses"]}
        self.assertIn(empty.id, courses)
        self.assertEqual(courses[empty.id]["students"], [])
        self.assertEqual(courses[empty.id]["start_time"], "20:30")
        self.assertNotIn(stopped.id, courses)

    async def test_manual_punch_creates_record_and_counts(self):
        first_id, _, _, course_a, _ = await self.seed()
        async with self.sessions() as db:
            result = await create_manual_punch(
                db, first_id, self.day, "18:35", course_a, "teacher@test"
            )
            await db.commit()
            self.assertEqual(result["event_code"], "MANUAL")
            self.assertIsNotNone(result["class_attendance_id"])
            raw = (
                await db.execute(select(PunchRawEvent).where(PunchRawEvent.id == result["id"]))
            ).scalar_one()
            self.assertEqual(raw.raw_message, "manual by teacher@test")
            daily = (
                await db.execute(
                    select(AttendanceDaily).where(AttendanceDaily.student_id == first_id)
                )
            ).scalar_one()
            self.assertEqual(daily.punch_count, 1)
            overview = await get_attendance_overview(db, self.day)
            students = {
                s["student_id"]: s
                for group in overview
                for course in group["courses"]
                for s in course["students"]
            }
            self.assertEqual(students[first_id]["punch_count"], 1)
            self.assertEqual(students[first_id]["first_punch"], "18:35")

    async def test_manual_punch_rejects_bad_time(self):
        first_id, _, _, course_a, _ = await self.seed()
        async with self.sessions() as db:
            with self.assertRaises(ValidationException):
                await create_manual_punch(db, first_id, self.day, "25:99", course_a, "teacher")

    async def test_delete_manual_punch_removes_record_and_reconciles(self):
        first_id, _, _, course_a, _ = await self.seed()
        async with self.sessions() as db:
            result = await create_manual_punch(
                db, first_id, self.day, "18:35", course_a, "teacher@test"
            )
            await db.commit()
            await delete_manual_punch(db, result["id"])
            await db.commit()
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(PunchRawEvent)), 0
            )
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(AttendanceDaily)), 0
            )
            record = await db.get(ClassAttendance, result["class_attendance_id"])
            self.assertEqual(record.punch_count, 0)
            self.assertIsNone(record.first_punch)
            self.assertIsNone(record.last_punch)
            self.assertEqual(record.status, "absent")

    async def test_delete_physical_punch_rejected(self):
        await self.seed()
        async with self.sessions() as db:
            await ingest_events(db, [
                self.event("physical", f"{self.day.isoformat()}T18:05:00+08:00", "A1111111"),
            ])
            await db.commit()
            raw_id = await db.scalar(
                select(PunchRawEvent.id).where(PunchRawEvent.event_id == "physical")
            )
            with self.assertRaises(ValidationException):
                await delete_manual_punch(db, raw_id)
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(PunchRawEvent)), 1
            )

    async def test_delete_manual_keeps_remaining_physical_punch(self):
        first_id, _, _, course_a, _ = await self.seed()
        async with self.sessions() as db:
            await ingest_events(db, [
                self.event("physical", f"{self.day.isoformat()}T18:05:00+08:00", "A1111111"),
            ])
            manual = await create_manual_punch(
                db, first_id, self.day, "18:35", course_a, "teacher@test"
            )
            await db.commit()
            await delete_manual_punch(db, manual["id"])
            await db.commit()
            daily = (
                await db.execute(
                    select(AttendanceDaily).where(AttendanceDaily.student_id == first_id)
                )
            ).scalar_one()
            self.assertEqual(daily.punch_count, 1)
            record = await db.get(ClassAttendance, manual["class_attendance_id"])
            self.assertEqual(record.punch_count, 1)
            self.assertEqual(_hhmm(record.first_punch), "18:05")
            self.assertEqual(record.status, "on_time")
            overview = await get_attendance_overview(db, self.day)
            students = {
                s["student_id"]: s
                for group in overview
                for course in group["courses"]
                for s in course["students"]
            }
            self.assertEqual(students[first_id]["punch_count"], 1)
            self.assertEqual(students[first_id]["first_punch"], "18:05")

    async def test_delete_manual_without_course(self):
        async with self.sessions() as db:
            extra = self.student("extra", "A4444444")
            branch = Branch(name="自習室")
            db.add_all([extra, branch])
            await db.flush()
            result = await create_manual_punch(
                db, extra.id, self.day, "14:20", None, "teacher", branch_id=branch.id
            )
            await db.commit()
            await delete_manual_punch(db, result["id"])
            await db.commit()
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(PunchRawEvent)), 0
            )
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(AttendanceDaily)), 0
            )
            overview = await get_attendance_overview(db, self.day)
            self.assertEqual(overview[-1]["courses"][0]["students"], [])

    async def test_overview_students_follow_enrollment_order(self):
        """簽到記錄的學生排序跟選課管理一致，不是姓名排序。"""
        async with self.sessions() as db:
            zoe = self.student("Zoe", "B1111111")
            amy = self.student("Amy", "B2222222")
            course = self.course("order", "1830", "1930")
            db.add_all([zoe, amy, course])
            await db.flush()
            db.add_all([
                Enrollment(
                    student_id=zoe.id,
                    course_id=course.id,
                    enrolled_at=datetime.combine(self.day - timedelta(days=10), time.min),
                ),
                Enrollment(
                    student_id=amy.id,
                    course_id=course.id,
                    enrolled_at=datetime.combine(self.day - timedelta(days=5), time.min),
                ),
            ])
            await db.commit()

            overview = await get_attendance_overview(db, self.day)

        courses = {c["course_id"]: c for g in overview for c in g["courses"]}
        self.assertEqual(
            [s["student_id"] for s in courses[course.id]["students"]],
            [zoe.id, amy.id],
        )

    async def test_overview_other_category_lists_students_without_course(self):
        first_id, _, _, _, _ = await self.seed()
        async with self.sessions() as db:
            extra = self.student("extra", "A4444444")
            db.add(extra)
            await db.commit()
            await ingest_events(db, [
                self.event("other1", f"{self.day.isoformat()}T12:00:00+08:00", "A4444444"),
            ])
            await db.commit()
            overview = await get_attendance_overview(db, self.day)

        other = overview[-1]
        self.assertEqual(other["branch"], "其他類別")
        self.assertIsNone(other["courses"][0]["course_id"])
        students = {s["student_id"]: s for s in other["courses"][0]["students"]}
        self.assertEqual(list(students), [extra.id])
        self.assertEqual(students[extra.id]["punch_count"], 1)
        self.assertEqual(students[extra.id]["first_punch"], "12:00")
        # 有課的學生不重複列在「其他類別」
        self.assertNotIn(first_id, students)

    async def test_manual_punch_without_course_uses_selected_branch(self):
        async with self.sessions() as db:
            extra = self.student("extra", "A4444444")
            branch = Branch(name="自習室")
            db.add_all([extra, branch])
            await db.flush()
            result = await create_manual_punch(
                db, extra.id, self.day, "14:20", None, "teacher", branch_id=branch.id
            )
            await db.commit()
            self.assertEqual(result["classroom"], "自習室")
            self.assertIsNone(result["class_attendance_id"])
            overview = await get_attendance_overview(db, self.day)
            other = overview[-1]
            self.assertEqual([s["student_id"] for s in other["courses"][0]["students"]], [extra.id])

    async def test_late_absence_and_approved_leave(self):
        first_id, second_id, third_id, course_id, _ = await self.seed()
        event = self.event("late", f"{self.day.isoformat()}T18:36:00+08:00", "A1111111")
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["attendance_status"], "late")
            record = (
                await db.execute(
                    select(ClassAttendance).where(ClassAttendance.student_id == first_id)
                )
            ).scalar_one()
            self.assertEqual(record.late_minutes, 6)
        async with self.sessions() as db:
            rows = await get_class_attendance(db, self.day, self.day, student_id=second_id, course_id=course_id)
            await db.commit()
            self.assertEqual(rows[0]["status"], "absent")
        async with self.sessions() as db:
            db.add(
                LeaveApplication(
                    student_id=third_id,
                    course_id=course_id,
                    leave_date=self.day,
                    leave_type="sick",
                    status="approved",
                )
            )
            await db.commit()
            rows = await get_class_attendance(db, self.day, self.day, student_id=third_id, course_id=course_id)
            await db.commit()
            self.assertEqual(rows[0]["status"], "leave")
            self.assertEqual(rows[0]["leave_type"], "sick")

    async def test_adjacent_classes_map_one_event_to_one_class(self):
        first_id, _, _, first_course_id, second_course_id = await self.seed()
        event = self.event("boundary", f"{self.day.isoformat()}T19:30:00+08:00", "A1111111")
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["course_id"], second_course_id)
            records = (
                await db.execute(
                    select(ClassAttendance).where(
                        ClassAttendance.student_id == first_id,
                        ClassAttendance.attendance_date == self.day,
                    )
                )
            ).scalars().all()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].course_id, second_course_id)
            self.assertEqual(records[0].punch_count, 1)
            self.assertNotEqual(records[0].course_id, first_course_id)

    async def test_abnormal_event_does_not_create_class_attendance(self):
        _, _, third_id, _, _ = await self.seed()
        event = self.event("m24", f"{self.day.isoformat()}T18:45:00+08:00", "A3333333", code="M24")
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["attendance_status"], "unmatched")
            self.assertEqual(
                await db.scalar(
                    select(func.count())
                    .select_from(ClassAttendance)
                    .where(ClassAttendance.student_id == third_id)
                ),
                0,
            )

    async def test_punch_creates_session_visible_to_parent(self):
        first_id, _, _, course_id, _ = await self.seed()
        async with self.sessions() as db:
            results = await ingest_events(
                db,
                [self.event("parent", f"{self.day.isoformat()}T18:32:00+08:00", "A1111111")],
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")

        async with self.sessions() as db:
            session = (
                await db.execute(
                    select(CommunicationCourseSession).where(
                        CommunicationCourseSession.course_id == course_id,
                        CommunicationCourseSession.entry_date == self.day,
                    )
                )
            ).scalar_one()
            self.assertTrue(session.punch_generated)
            rows = await get_session_entries(db, first_id, self.day, self.day)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["arrival_time"], "18:32")
            self.assertEqual(rows[0]["departure_time"], "18:32")

        async with self.sessions() as db:
            await ingest_events(
                db,
                [self.event("parent2", f"{self.day.isoformat()}T19:05:00+08:00", "A1111111")],
            )
            await db.commit()
            self.assertEqual(
                await db.scalar(
                    select(func.count()).select_from(CommunicationCourseSession)
                ),
                1,
            )
            self.assertEqual(
                await db.scalar(
                    select(func.count()).select_from(CommunicationSessionStudent)
                ),
                1,
            )
            rows = await get_session_entries(db, first_id, self.day, self.day)
            self.assertEqual(rows[0]["arrival_time"], "18:32")
            self.assertEqual(rows[0]["departure_time"], "19:05")

    async def test_teacher_created_session_is_not_marked_or_overwritten(self):
        first_id, _, _, course_id, _ = await self.seed()
        async with self.sessions() as db:
            session = CommunicationCourseSession(
                course_id=course_id,
                entry_date=self.day,
                class_progress="teacher content",
            )
            db.add(session)
            await db.flush()
            db.add(CommunicationSessionStudent(session_id=session.id, student_id=first_id))
            await db.commit()

        async with self.sessions() as db:
            await ingest_events(
                db,
                [self.event("teacher", f"{self.day.isoformat()}T18:32:00+08:00", "A1111111")],
            )
            await db.commit()

        async with self.sessions() as db:
            session = (
                await db.execute(
                    select(CommunicationCourseSession).where(
                        CommunicationCourseSession.course_id == course_id
                    )
                )
            ).scalar_one()
            self.assertFalse(session.punch_generated)
            self.assertEqual(session.class_progress, "teacher content")
            self.assertEqual(
                await db.scalar(
                    select(func.count()).select_from(CommunicationSessionStudent)
                ),
                1,
            )
            rows = await get_session_entries(db, first_id, self.day, self.day)
            self.assertEqual(rows[0]["arrival_time"], "18:32")

    async def test_inactive_teaching_course_does_not_create_session(self):
        first_id, _, _, course_id, _ = await self.seed()
        async with self.sessions() as db:
            course = await db.get(Course, course_id)
            course.is_teaching = False
            await db.commit()
            results = await ingest_events(
                db,
                [self.event("not-teaching", f"{self.day.isoformat()}T18:32:00+08:00", "A1111111")],
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
        async with self.sessions() as db:
            self.assertEqual(
                await db.scalar(
                    select(func.count()).select_from(CommunicationCourseSession)
                ),
                0,
            )
            self.assertEqual(await get_session_entries(db, first_id, self.day, self.day), [])

    async def test_makeup_class_does_not_create_session(self):
        _, second_id, _, course_id, _ = await self.seed()
        makeup_day = self.day + timedelta(days=1)
        async with self.sessions() as db:
            db.add(
                MakeupClass(
                    student_id=second_id,
                    course_id=course_id,
                    makeup_date=makeup_day,
                    start_time=time(18, 0),
                    end_time=time(19, 0),
                    status="scheduled",
                )
            )
            await db.commit()
            await ingest_events(
                db,
                [self.event("makeup-session", f"{makeup_day.isoformat()}T18:00:00+08:00", "A2222222")],
            )
            await db.commit()
        async with self.sessions() as db:
            self.assertEqual(
                await db.scalar(
                    select(func.count()).select_from(CommunicationCourseSession)
                ),
                0,
            )

    async def test_makeup_class_and_unknown_card_are_stored(self):
        _, second_id, _, course_id, _ = await self.seed()
        makeup_day = self.day + timedelta(days=1)
        async with self.sessions() as db:
            db.add(
                MakeupClass(
                    student_id=second_id,
                    course_id=course_id,
                    makeup_date=makeup_day,
                    start_time=time(18, 0),
                    end_time=time(19, 0),
                    status="scheduled",
                )
            )
            await db.commit()
        async with self.sessions() as db:
            results = await ingest_events(
                db,
                [self.event("makeup", f"{makeup_day.isoformat()}T18:00:00+08:00", "A2222222")],
            )
            await db.commit()
            self.assertEqual(results[0]["session_type"], "makeup")
        async with self.sessions() as db:
            results = await ingest_events(
                db,
                [self.event("unknown", f"{self.day.isoformat()}T18:00:00+08:00", "A9999999")],
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "unknown_card")
            self.assertTrue(results[0]["stored"])
            self.assertEqual(await db.scalar(select(func.count()).select_from(PunchRawEvent)), 2)

    # -- 同日多堂課 + 人臉 + 跨午夜 ---------------------------------------

    async def test_m108_face_is_attendance(self):
        first_id, _, _, course_id, _ = await self.seed()
        event = self.event(
            "face", f"{self.day.isoformat()}T18:32:00+08:00", "A1111111", code="M108"
        )
        async with self.sessions() as db:
            results = await ingest_events(db, [event])
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["course_id"], course_id)
            self.assertEqual(results[0]["attendance_status"], "on_time")

    async def _seed_two_class_day(self, name, card):
        async with self.sessions() as db:
            student = self.student(name, card)
            course_a = self.course("A", "1800", "1930")
            course_b = self.course("B", "2000", "2130")
            db.add_all([student, course_a, course_b])
            await db.flush()
            db.add_all(
                [
                    self.enrollment(student.id, course_a.id),
                    self.enrollment(student.id, course_b.id),
                ]
            )
            await db.commit()
            return student.id, course_a.id, course_b.id

    async def test_two_classes_same_day_in_out_by_gap_midpoint(self):
        student_id, course_a, course_b = await self._seed_two_class_day("gap", "A4444444")
        day = self.day.isoformat()
        async with self.sessions() as db:
            await ingest_events(
                db,
                [
                    self.event("a-in", f"{day}T18:02:00+08:00", "A4444444"),
                    self.event("a-out", f"{day}T19:40:00+08:00", "A4444444"),
                    self.event("b-in", f"{day}T20:05:00+08:00", "A4444444"),
                    self.event("b-out", f"{day}T21:35:00+08:00", "A4444444"),
                ],
            )
            await db.commit()
            rows = {
                r.course_id: r
                for r in (
                    await db.execute(
                        select(ClassAttendance).where(ClassAttendance.student_id == student_id)
                    )
                )
                .scalars()
                .all()
            }
            self.assertEqual(_hhmm(rows[course_a].first_punch), "18:02")
            self.assertEqual(_hhmm(rows[course_a].last_punch), "19:40")
            self.assertEqual(_hhmm(rows[course_b].first_punch), "20:05")
            self.assertEqual(_hhmm(rows[course_b].last_punch), "21:35")

    async def test_departure_after_midpoint_counts_as_next_class_arrival(self):
        # A=18:00-19:30、B=20:00-21:30，中間點 19:45。19:50 的打卡應歸 B（到班），
        # A 不記該筆為離班（last_punch 仍為 18:00）。
        student_id, course_a, course_b = await self._seed_two_class_day("mid", "A5555555")
        day = self.day.isoformat()
        async with self.sessions() as db:
            await ingest_events(
                db,
                [
                    self.event("in", f"{day}T18:00:00+08:00", "A5555555"),
                    self.event("between", f"{day}T19:50:00+08:00", "A5555555"),
                ],
            )
            await db.commit()
            rows = {
                r.course_id: r
                for r in (
                    await db.execute(
                        select(ClassAttendance).where(ClassAttendance.student_id == student_id)
                    )
                )
                .scalars()
                .all()
            }
            self.assertEqual(_hhmm(rows[course_a].first_punch), "18:00")
            self.assertEqual(_hhmm(rows[course_a].last_punch), "18:00")
            self.assertEqual(_hhmm(rows[course_b].first_punch), "19:50")

    async def test_cross_midnight_class_is_matched(self):
        # 23:00 跨到隔天 00:30 的班，隔天 00:10 打卡仍應命中（跨午夜防呆）
        async with self.sessions() as db:
            student = self.student("night", "A6666666")
            course = self.course("night", "2300", "0030")
            db.add_all([student, course])
            await db.flush()
            db.add(self.enrollment(student.id, course.id))
            await db.commit()
            student_id, course_id = student.id, course.id
        next_day = (self.day + timedelta(days=1)).isoformat()
        async with self.sessions() as db:
            results = await ingest_events(
                db, [self.event("midnight", f"{next_day}T00:10:00+08:00", "A6666666")]
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["course_id"], course_id)
            self.assertEqual(results[0]["session_type"], "regular")

    async def test_punch_far_from_any_class_is_unmatched(self):
        first_id, _, _, _, _ = await self.seed()
        async with self.sessions() as db:
            results = await ingest_events(
                db, [self.event("far", f"{self.day.isoformat()}T14:00:00+08:00", "A1111111")]
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["attendance_status"], "unmatched")
            self.assertIsNone(results[0]["class_attendance_id"])
            self.assertEqual(
                await db.scalar(
                    select(func.count())
                    .select_from(ClassAttendance)
                    .where(ClassAttendance.student_id == first_id)
                ),
                0,
            )


    async def test_digit_only_padded_hex_card_matches_punch(self):
        # 16 碼補零 hex 全數字不可被當十進位，否則刷卡對不到學生
        self.assertIn(0x24882696, stored_card_candidates("0000000024882696"))
        self.assertNotIn(0x017BAE08, stored_card_candidates("0000000024882696"))
        self.assertIn(12345678, stored_card_candidates("12345678"))

        async with self.sessions() as db:
            student = self.student("digit-card", "0000000024882696")
            course = self.course("digit", "1800", "1900")
            db.add_all([student, course])
            await db.flush()
            db.add(self.enrollment(student.id, course.id))
            await db.commit()
            student_id, course_id = student.id, course.id

        async with self.sessions() as db:
            results = await ingest_events(
                db, [self.event("digit-punch", f"{self.day.isoformat()}T18:00:00+08:00", "24882696")]
            )
            await db.commit()
            self.assertEqual(results[0]["status"], "ok")
            self.assertEqual(results[0]["student_id"], student_id)
            self.assertEqual(results[0]["course_id"], course_id)


if __name__ == "__main__":
    unittest.main()
