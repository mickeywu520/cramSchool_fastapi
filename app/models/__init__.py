"""SQLAlchemy ORM models."""

from app.models.user import User
from app.models.student import Student
from app.models.teacher import Teacher, TeacherSubject
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.leave import LeaveApplication
from app.models.makeup import MakeupClass
from app.models.makeup_room import MakeupRoom, MakeupRoomSlot
from app.models.communication import CommunicationBookEntry
from app.models.homework import HomeworkRecord
from app.models.reminder import Reminder
from app.models.parent_feedback import ParentFeedback
from app.models.exam_score import ExamScore
from app.models.announcement import Announcement
from app.models.honor import Honor
from app.models.banner import Banner
from app.models.refresh_token import RefreshToken
from app.models.password_reset_token import PasswordResetToken
from app.models.about_card import AboutCard
from app.models.branch import Branch
from app.models.communication_session import CommunicationCourseSession, CommunicationSessionStudent
from app.models.attendance import AttendanceDaily, ClassAttendance, PunchRawEvent
from app.models.site_setting import SiteSetting
from app.models.meal import MealItem, MealDailyMenu, MealOrder, MealTopup, MealLock, MealRoster, MealSetting

__all__ = [
    "User",
    "Student",
    "Teacher",
    "TeacherSubject",
    "Course",
    "Enrollment",
    "LeaveApplication",
    "MakeupClass",
    "MakeupRoom",
    "MakeupRoomSlot",
    "CommunicationBookEntry",
    "HomeworkRecord",
    "Reminder",
    "ParentFeedback",
    "ExamScore",
    "Announcement",
    "Honor",
    "Banner",
    "RefreshToken",
    "PasswordResetToken",
    "AboutCard",
    "Branch",
    "CommunicationCourseSession",
    "CommunicationSessionStudent",
    "AttendanceDaily",
    "ClassAttendance",
    "PunchRawEvent",
    "SiteSetting",
    "MealItem",
    "MealDailyMenu",
    "MealOrder",
    "MealTopup",
    "MealLock",
    "MealRoster",
    "MealSetting",
]