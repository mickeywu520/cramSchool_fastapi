"""API request logging middleware."""

import contextvars
import logging
import re
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.logging import AccessFormatter

logger = logging.getLogger("cramschool.api")

HEALTH_PATH = "/api/v1/health"

# 目前請求的使用者（由 auth_middleware 寫入 request.state.log_user），
# 純 ASGI middleware 在請求結束時設定，讓同一個 task 的 uvicorn access log 也讀得到。
current_log_user: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "log_user", default=None
)

# 給 GCP log 看的請求說明：依 method + 路徑比對，第一個命中就回傳；
# 只看路徑樣式（不含 body），所以 OPTIONS 預檢請求也會帶上同一句說明。
_ROUTE_LABELS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    # 數位聯絡簿（家長）
    ("*", re.compile(r"^/api/v1/communication/entries/[^/]+/feedback$"), "家長簽核"),
    ("GET", re.compile(r"^/api/v1/communication/entries$"), "家長查看聯絡簿"),
    ("GET", re.compile(r"^/api/v1/communication/weekly$"), "家長查看每週聯絡簿"),
    # 登入／帳號
    ("POST", re.compile(r"^/api/v1/auth/register$"), "註冊帳號"),
    ("POST", re.compile(r"^/api/v1/auth/login$"), "登入"),
    ("POST", re.compile(r"^/api/v1/auth/logout$"), "登出"),
    ("POST", re.compile(r"^/api/v1/auth/refresh$"), "更新登入狀態"),
    ("POST", re.compile(r"^/api/v1/auth/forgot-password$"), "忘記密碼"),
    ("POST", re.compile(r"^/api/v1/auth/reset-password$"), "重設密碼"),
    ("GET", re.compile(r"^/api/v1/auth/reset-password/verify$"), "驗證重設密碼連結"),
    ("GET", re.compile(r"^/api/v1/auth/check-username$"), "檢查帳號是否可用"),
    # 後台：聯絡簿
    ("GET", re.compile(r"^/api/v1/admin/communication-sessions$"), "查詢聯絡簿列表"),
    ("POST", re.compile(r"^/api/v1/admin/communication-sessions$"), "建立聯絡簿"),
    ("GET", re.compile(r"^/api/v1/admin/communication-sessions/\d+$"), "讀取聯絡簿"),
    ("PUT", re.compile(r"^/api/v1/admin/communication-sessions/\d+$"), "儲存聯絡簿"),
    ("DELETE", re.compile(r"^/api/v1/admin/communication-sessions/\d+$"), "刪除聯絡簿"),
    ("GET", re.compile(r"^/api/v1/admin/entries$"), "查詢舊聯絡簿列表"),
    # 後台：課程／選課／學生
    ("GET", re.compile(r"^/api/v1/admin/students$"), "查詢選課學生名單"),
    ("GET", re.compile(r"^/api/v1/admin/student-registrations$"), "查詢學生註冊資料"),
    ("PUT", re.compile(r"^/api/v1/admin/student-registrations/"), "更新學生註冊資料"),
    ("POST", re.compile(r"^/api/v1/admin/courses/batch-toggle$"), "批次切換課程上下架"),
    ("GET", re.compile(r"^/api/v1/admin/course-filters$"), "查詢課程篩選選項"),
    ("GET", re.compile(r"^/api/v1/admin/courses$"), "查詢課程列表"),
    ("POST", re.compile(r"^/api/v1/admin/courses$"), "建立課程"),
    ("PUT", re.compile(r"^/api/v1/admin/courses/\d+$"), "更新課程"),
    ("DELETE", re.compile(r"^/api/v1/admin/courses/\d+$"), "刪除課程"),
    ("GET", re.compile(r"^/api/v1/admin/enrollments$"), "查詢選課名單"),
    ("POST", re.compile(r"^/api/v1/admin/enrollments$"), "新增選課"),
    ("DELETE", re.compile(r"^/api/v1/admin/enrollments/\d+$"), "移除選課"),
    ("POST", re.compile(r"^/api/v1/admin/enrollments/batch$"), "批次新增選課"),
    ("POST", re.compile(r"^/api/v1/admin/enrollments/batch-copy$"), "批次複製選課"),
    ("GET", re.compile(r"^/api/v1/admin/export/all-courses$"), "匯出所有課程"),
    # 後台：分校／帳號
    ("GET", re.compile(r"^/api/v1/admin/branches$"), "查詢分校列表"),
    ("POST", re.compile(r"^/api/v1/admin/branches$"), "建立分校"),
    ("PUT", re.compile(r"^/api/v1/admin/branches/\d+$"), "更新分校"),
    ("DELETE", re.compile(r"^/api/v1/admin/branches/\d+$"), "刪除分校"),
    ("GET", re.compile(r"^/api/v1/admin/users$"), "查詢後台帳號"),
    ("POST", re.compile(r"^/api/v1/admin/users$"), "建立後台帳號"),
    ("PUT", re.compile(r"^/api/v1/admin/users/\d+/reset-password$"), "重設後台帳號密碼"),
    ("PUT", re.compile(r"^/api/v1/admin/users/\d+$"), "更新後台帳號"),
    ("DELETE", re.compile(r"^/api/v1/admin/users/\d+$"), "刪除後台帳號"),
    ("GET", re.compile(r"^/api/v1/admin/accounts$"), "查詢帳號管理列表"),
    ("DELETE", re.compile(r"^/api/v1/admin/accounts/\d+$"), "刪除帳號"),
    # 後台：補課教室
    ("GET", re.compile(r"^/api/v1/admin/makeup-rooms$"), "查詢補課教室"),
    ("POST", re.compile(r"^/api/v1/admin/makeup-rooms$"), "建立補課教室"),
    ("PUT", re.compile(r"^/api/v1/admin/makeup-rooms/\d+/slots/\d+$"), "更新補課教室時段"),
    ("POST", re.compile(r"^/api/v1/admin/makeup-rooms/\d+/slots$"), "新增補課教室時段"),
    ("DELETE", re.compile(r"^/api/v1/admin/makeup-rooms/\d+/slots/\d+$"), "刪除補課教室時段"),
    ("PUT", re.compile(r"^/api/v1/admin/makeup-rooms/\d+$"), "更新補課教室"),
    ("DELETE", re.compile(r"^/api/v1/admin/makeup-rooms/\d+$"), "刪除補課教室"),
    # 請假／補課
    ("POST", re.compile(r"^/api/v1/leave/applications/\d+/review$"), "審核請假"),
    ("POST", re.compile(r"^/api/v1/leave/applications$"), "提出請假"),
    ("GET", re.compile(r"^/api/v1/leave/applications/all$"), "查詢全部請假"),
    ("GET", re.compile(r"^/api/v1/leave/applications$"), "查詢請假紀錄"),
    ("PUT", re.compile(r"^/api/v1/leave/applications/\d+$"), "修改請假"),
    ("DELETE", re.compile(r"^/api/v1/leave/applications/\d+$"), "取消請假"),
    ("GET", re.compile(r"^/api/v1/leave/pending$"), "查詢待審請假"),
    ("GET", re.compile(r"^/api/v1/leave/rules$"), "查詢請假規則"),
    ("GET", re.compile(r"^/api/v1/leave/makeup"), "查詢補課"),
    ("POST", re.compile(r"^/api/v1/leave/makeup$"), "新增補課"),
    # 打卡／出勤
    ("POST", re.compile(r"^/api/v1/punch-events$"), "卡鐘打卡"),
    ("POST", re.compile(r"^/api/v1/attendance/manual$"), "手動補登考勤"),
    ("GET", re.compile(r"^/api/v1/attendance/daily$"), "查詢每日考勤"),
    ("GET", re.compile(r"^/api/v1/attendance/overview$"), "查詢考勤總覽"),
    ("GET", re.compile(r"^/api/v1/attendance/events$"), "查詢考勤紀錄"),
    ("DELETE", re.compile(r"^/api/v1/attendance/events/\d+$"), "刪除手動補登考勤"),
    ("GET", re.compile(r"^/api/v1/attendance/class$"), "查詢課堂簽到紀錄"),
    ("GET", re.compile(r"^/api/v1/student/attendance"), "學生查詢考勤"),
    ("GET", re.compile(r"^/api/v1/student/me$"), "學生查看個人資料"),
    ("PUT", re.compile(r"^/api/v1/student/me$"), "學生更新個人資料"),
    ("GET", re.compile(r"^/api/v1/student/mine$"), "家長查看子女資料"),
    ("POST", re.compile(r"^/api/v1/student/children$"), "家長新增子女"),
    ("GET", re.compile(r"^/api/v1/student/progress$"), "查看學習進度"),
    ("GET", re.compile(r"^/api/v1/student/courses$"), "查看學生選課"),
    ("GET", re.compile(r"^/api/v1/student/score-history$"), "查看成績紀錄"),
    ("GET", re.compile(r"^/api/v1/student/exams$"), "查看考試紀錄"),
    ("GET", re.compile(r"^/api/v1/student/homework$"), "查看作業紀錄"),
    ("POST", re.compile(r"^/api/v1/student/avatar$"), "更新學生頭像"),
    ("POST", re.compile(r"^/api/v1/courses/\d+/enroll$"), "學生選課"),
    ("POST", re.compile(r"^/api/v1/courses/\d+/drop$"), "學生退選"),
    ("GET", re.compile(r"^/api/v1/courses$"), "查詢課程列表"),
    ("GET", re.compile(r"^/api/v1/courses/\d+$"), "查詢課程詳情"),
    # 人資同步
    ("POST", re.compile(r"^/api/v1/hr/course-headcounts$"), "人資課堂人數同步"),
    # 公開內容
    ("GET", re.compile(r"^/api/v1/homepage$"), "查詢首頁資料"),
    ("GET", re.compile(r"^/api/v1/announcements"), "查詢公告"),
    ("POST", re.compile(r"^/api/v1/announcements$"), "建立公告"),
    ("GET", re.compile(r"^/api/v1/banners"), "查詢輪播圖"),
    ("POST", re.compile(r"^/api/v1/banners$"), "建立輪播圖"),
    ("PUT", re.compile(r"^/api/v1/banners/reorder$"), "調整輪播圖順序"),
    ("PUT", re.compile(r"^/api/v1/banners/\d+$"), "更新輪播圖"),
    ("DELETE", re.compile(r"^/api/v1/banners/\d+$"), "刪除輪播圖"),
    ("GET", re.compile(r"^/api/v1/teachers"), "查詢師資"),
    ("POST", re.compile(r"^/api/v1/teachers$"), "建立師資"),
    ("PUT", re.compile(r"^/api/v1/teachers/\d+$"), "更新師資"),
    ("DELETE", re.compile(r"^/api/v1/teachers/\d+$"), "刪除師資"),
    ("GET", re.compile(r"^/api/v1/honors"), "查詢榮譽榜"),
    ("POST", re.compile(r"^/api/v1/honors$"), "建立榮譽榜"),
    ("PUT", re.compile(r"^/api/v1/honors/\d+$"), "更新榮譽榜"),
    ("DELETE", re.compile(r"^/api/v1/honors/\d+$"), "刪除榮譽榜"),
    ("GET", re.compile(r"^/api/v1/about-cards"), "查詢關於我們卡片"),
    ("POST", re.compile(r"^/api/v1/about-cards$"), "建立關於我們卡片"),
    ("PUT", re.compile(r"^/api/v1/about-cards/reorder$"), "調整關於我們卡片順序"),
    ("PUT", re.compile(r"^/api/v1/about-cards/\d+$"), "更新關於我們卡片"),
    ("DELETE", re.compile(r"^/api/v1/about-cards/\d+$"), "刪除關於我們卡片"),
    ("GET", re.compile(r"^/api/v1/settings/banner-interval$"), "查詢輪播間隔設定"),
    ("PUT", re.compile(r"^/api/v1/settings/banner-interval$"), "更新輪播間隔設定"),
    ("POST", re.compile(r"^/api/v1/upload/image/"), "上傳圖片"),
)


def describe_request(method: str, path: str) -> str:
    """回傳請求的中文說明；沒有對應規則回空字串。"""
    clean_path = path.split("?", 1)[0]
    for rule_method, pattern, label in _ROUTE_LABELS:
        if (rule_method == "*" or rule_method == method) and pattern.match(clean_path):
            return label
    return ""


class HealthLogFilter(logging.Filter):
    """健康檢查請求太吵，不寫入 log。"""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            return str(args[2]).split("?", 1)[0] != HEALTH_PATH
        return True


class DetailedAccessFormatter(AccessFormatter):
    """在 uvicorn access log 行尾補上請求說明與目前使用者（例：| 家長簽核 | 用戶=...）。"""

    def formatMessage(self, record: logging.LogRecord) -> str:
        line = super().formatMessage(record)
        suffix = ""
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            detail = describe_request(str(args[1]), str(args[2]))
            if detail:
                suffix += f" | {detail}"
        user = current_log_user.get()
        if user:
            suffix += f" | 用戶={user}"
        return f"{line}{suffix}"


def install_access_log_hooks() -> None:
    """套用 uvicorn access log 的說明與健康檢查靜音（須在 uvicorn 設定 logging 之後呼叫）。"""
    handlers = logging.getLogger("uvicorn.access").handlers
    for handler in handlers:
        if not any(isinstance(f, HealthLogFilter) for f in handler.filters):
            handler.addFilter(HealthLogFilter())
        old = handler.formatter
        if isinstance(old, DetailedAccessFormatter):
            continue
        handler.setFormatter(DetailedAccessFormatter(
            fmt=getattr(old, "_fmt", None)
            or '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            datefmt=getattr(old, "datefmt", None),
            use_colors=getattr(old, "use_colors", None),
        ))


class RequestLoggingMiddleware:
    """純 ASGI middleware：記錄請求說明與使用者，健康檢查不記。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == HEALTH_PATH:
            await self.app(scope, receive, send)
            return
        start_time = time.time()
        status_code = 0

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        current_log_user.set(None)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            user_label = scope.get("state", {}).get("log_user")
            if user_label:
                current_log_user.set(user_label)
            duration_ms = (time.time() - start_time) * 1000
            method = scope.get("method", "")
            detail = describe_request(method, path)
            logger.info(
                "%s %s -> %s (%.0fms)%s%s",
                method,
                path,
                status_code,
                duration_ms,
                f" | {detail}" if detail else "",
                f" | 用戶={user_label}" if user_label else "",
            )
