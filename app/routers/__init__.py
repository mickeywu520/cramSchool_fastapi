"""API routers."""

from app.routers.admin import router as admin_router
from app.routers.auth import router as auth_router
from app.routers.student import router as student_router
from app.routers.teacher import router as teacher_router
from app.routers.course import router as course_router
from app.routers.leave import router as leave_router
from app.routers.makeup_room import router as makeup_room_router
from app.routers.communication import router as communication_router
from app.routers.honor import router as honor_router
from app.routers.announcement import router as announcement_router
from app.routers.banner import router as banner_router
from app.routers.homepage import router as homepage_router
from app.routers.about_card import router as about_card_router
from app.routers.settings import router as settings_router
from app.routers.upload import router as upload_router
from app.routers.punch import router as punch_router
from app.routers.hr import router as hr_router
from app.routers.meal import router as meal_router

routers = [
    admin_router,
    auth_router,
    student_router,
    teacher_router,
    course_router,
    leave_router,
    makeup_room_router,
    communication_router,
    honor_router,
    announcement_router,
    banner_router,
    homepage_router,
    about_card_router,
    settings_router,
    upload_router,
    punch_router,
    hr_router,
    meal_router,
]