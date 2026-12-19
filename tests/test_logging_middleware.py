"""請求 log 說明、健康檢查靜音測試。"""

import asyncio
import io
import logging
import unittest

from app.middleware.logging_middleware import (
    DetailedAccessFormatter,
    HealthLogFilter,
    RequestLoggingMiddleware,
    current_log_user,
    describe_request,
    install_access_log_hooks,
)


class RequestLoggingTest(unittest.TestCase):
    def test_feedback_label_for_options_and_post(self):
        path = "/api/v1/communication/entries/1290/feedback"
        self.assertEqual(describe_request("OPTIONS", path), "家長簽核")
        self.assertEqual(describe_request("POST", path), "家長簽核")

    def test_method_specific_labels(self):
        self.assertEqual(
            describe_request("POST", "/api/v1/admin/communication-sessions?x=1"),
            "建立聯絡簿",
        )
        self.assertEqual(
            describe_request("DELETE", "/api/v1/admin/communication-sessions/139"),
            "刪除聯絡簿",
        )
        self.assertEqual(describe_request("POST", "/api/v1/auth/login"), "登入")
        self.assertEqual(describe_request("GET", "/api/v1/health"), "")

    def test_health_log_filter(self):
        health = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:1234", "GET", "/api/v1/health", "1.1", 200), None,
        )
        other = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:1234", "GET", "/api/v1/health-extra", "1.1", 200), None,
        )
        f = HealthLogFilter()
        self.assertFalse(f.filter(health))
        self.assertTrue(f.filter(other))

    def test_access_formatter_appends_detail(self):
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0,
            '%s - "%s %s HTTP/%s" %d',
            ("172.18.0.1:47728", "OPTIONS",
             "/api/v1/communication/entries/1290/feedback", "1.1", 200),
            None,
        )
        formatter = DetailedAccessFormatter(
            fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False,
        )
        line = formatter.formatMessage(record)
        self.assertTrue(line.endswith('feedback HTTP/1.1" 200 OK | 家長簽核'), line)

    def test_access_formatter_appends_user(self):
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0,
            '%s - "%s %s HTTP/%s" %d',
            ("172.18.0.1:1", "POST", "/api/v1/auth/login", "1.1", 200),
            None,
        )
        formatter = DetailedAccessFormatter(
            fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False,
        )
        token = current_log_user.set("mickey@gmail.com(admin,#1)")
        try:
            line = formatter.formatMessage(record)
        finally:
            current_log_user.reset(token)
        self.assertTrue(
            line.endswith("200 OK | 登入 | 用戶=mickey@gmail.com(admin,#1)"), line
        )

    def test_middleware_exposes_scope_user_to_access_log(self):
        async def run():
            async def app(scope, receive, send):
                scope["state"] = {"log_user": "kid(student,#7)"}
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b""})

            middleware = RequestLoggingMiddleware(app)

            async def send(message):
                pass

            await middleware(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/api/v1/student/me",
                    "state": {},
                },
                None,
                send,
            )
            return current_log_user.get()

        self.assertEqual(asyncio.run(run()), "kid(student,#7)")

    def test_install_hooks_on_uvicorn_access_handler(self):
        access = logging.getLogger("uvicorn.access")
        old_handlers = access.handlers[:]
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        from uvicorn.logging import AccessFormatter
        handler.setFormatter(AccessFormatter(
            fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False,
        ))
        access.handlers = [handler]
        old_level = access.level
        access.setLevel(logging.INFO)
        try:
            install_access_log_hooks()
            access.info(
                '%s - "%s %s HTTP/%s" %d',
                "172.18.0.1:1", "POST", "/api/v1/communication/entries/1/feedback",
                "1.1", 200,
            )
            access.info(
                '%s - "%s %s HTTP/%s" %d',
                "172.18.0.1:1", "GET", "/api/v1/health", "1.1", 200,
            )
            output = stream.getvalue()
            self.assertIn("200 OK | 家長簽核", output)
            self.assertNotIn("/api/v1/health", output)
        finally:
            access.handlers = old_handlers
            access.setLevel(old_level)


if __name__ == "__main__":
    unittest.main()
