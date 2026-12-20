"""Brevo SMTP 測試寄信腳本。

用法（在 backend/ 目錄執行）：
    py -3.10 scripts/test_brevo_smtp.py
    py -3.10 scripts/test_brevo_smtp.py someone@example.com

會讀取 backend/.env 的 BREVO_SMTP_* 設定；收件者預設 mickeywu520@gmail.com。
"""

from __future__ import annotations

import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
DEFAULT_RECIPIENT = "mickeywu520@gmail.com"


def load_env_file(path: Path) -> None:
    """讀取簡單的 KEY=VALUE .env；已存在的環境變數優先。"""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if key:
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


def main() -> int:
    load_env_file(ENV_FILE)

    host = os.getenv("BREVO_SMTP_HOST", "smtp-relay.brevo.com")
    port_text = os.getenv("BREVO_SMTP_PORT", "587")
    user = os.getenv("BREVO_SMTP_USER", "")
    password = os.getenv("BREVO_SMTP_PASSWORD", "")
    from_email = os.getenv("BREVO_SMTP_FROM_EMAIL", "")
    from_name = os.getenv("BREVO_SMTP_FROM_NAME", "禾笙文理補習班")
    recipient = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_RECIPIENT

    missing = [
        name
        for name, value in (
            ("BREVO_SMTP_USER", user),
            ("BREVO_SMTP_PASSWORD", password),
            ("BREVO_SMTP_FROM_EMAIL", from_email),
        )
        if not value
    ]
    if missing:
        print(f"缺少設定：{', '.join(missing)}")
        print(f"請放到 {ENV_FILE} 或設為環境變數。")
        return 1

    try:
        port = int(port_text)
    except ValueError:
        print(f"BREVO_SMTP_PORT 格式錯誤：{port_text!r}")
        return 1

    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = recipient
    msg["Subject"] = "禾笙文理補習班 Brevo SMTP 測試"
    msg.set_content("這是一封 Brevo SMTP 測試信。若您收到此信，表示 SMTP 設定正常。")
    msg.add_alternative(
        """
        <div style="max-width:520px;margin:0 auto;font-family:Arial,sans-serif;color:#333">
          <div style="background:#27889b;border-radius:12px 12px 0 0;padding:20px;text-align:center">
            <h2 style="color:#fff;margin:0">禾笙文理補習班</h2>
          </div>
          <div style="border:1px solid #eee;border-top:none;border-radius:0 0 12px 12px;padding:24px">
            <p>您好，</p>
            <p>這是一封 <b>Brevo SMTP 測試信</b>。若您收到此信，表示 SMTP 設定正常。</p>
            <p style="font-size:13px;color:#888">寄件時間：測試腳本執行時</p>
          </div>
        </div>
        """,
        subtype="html",
    )

    print(f"SMTP: {host}:{port}")
    print(f"寄件者: {msg['From']}")
    print(f"收件者: {recipient}")

    try:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            server.login(user, password)
            print("登入成功")
            refused = server.send_message(msg)
            if refused:
                print(f"部分收件者被拒絕：{refused}")
                return 3
            print("寄送成功")
    except smtplib.SMTPAuthenticationError as exc:
        print(f"登入失敗（帳號或 SMTP key 錯誤）：{exc.smtp_code} {exc.smtp_error!r}")
        return 2
    except (smtplib.SMTPException, OSError) as exc:
        print(f"寄送失敗：{type(exc).__name__}: {exc}")
        return 3

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
