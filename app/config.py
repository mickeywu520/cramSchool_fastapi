"""Application configuration loaded from environment variables."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Application
    APP_NAME: str = "CramSchool API"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/cramschool.db"

    # JWT
    SECRET_KEY: str = "change-me-to-a-random-secret-key-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # CORS
    CORS_ORIGINS: list[str] = [
        "http://localhost:4200",
        "http://127.0.0.1:4200",
        "https://cramschool-b4d52.web.app",
        "https://cramschool-b4d52.firebaseapp.com",
        "https://www.gateway2go.bond",
        "https://api.gateway2go.bond",
        "https://www.hsedu.com.tw",
        "https://api.hsedu.com.tw",
    ]

    # Upload
    UPLOAD_DIR: str = "uploads"
    MAX_UPLOAD_SIZE_MB: int = 5

    # SMTP (Email)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""

    # Brevo SMTP（有設定時優先使用，未設定才回退到上方 SMTP_*）
    BREVO_SMTP_HOST: str = ""
    BREVO_SMTP_PORT: int = 587
    BREVO_SMTP_USER: str = ""
    BREVO_SMTP_PASSWORD: str = ""
    BREVO_SMTP_FROM_NAME: str = "禾笙文理補習班"
    BREVO_SMTP_FROM_EMAIL: str = ""
    FRONTEND_URL: str = "https://www.hsedu.com.tw"

    # Browser Cache (public GET APIs)
    # 九月底 production 前請設 0（更新即時顯示），production 後再調整秒數
    PUBLIC_CACHE_MAX_AGE: int = 0
    PUBLIC_CACHE_STALE_WHILE_REVALIDATE: int = 86400

    # Punch clock (SOYAL 打卡機中介軟體)
    # 中介軟體以 X-Api-Key 呼叫 POST /api/v1/punch-events，不用 JWT
    PUNCH_API_KEY: str = ""
    PUNCH_ATTENDANCE_LATE_MINUTES: int = 5
    PUNCH_ATTENDANCE_BEFORE_MINUTES: int = 30
    PUNCH_ATTENDANCE_AFTER_MINUTES: int = 30

    # 人資系統同步用（X-Api-Key 呼叫 POST /api/v1/hr/course-headcounts）
    HR_SYNC_API_KEY: str = ""

    def public_cache_control(self) -> str:
        if self.PUBLIC_CACHE_MAX_AGE <= 0:
            return "no-store"
        return (
            f"public, max-age={self.PUBLIC_CACHE_MAX_AGE}, "
            f"stale-while-revalidate={self.PUBLIC_CACHE_STALE_WHILE_REVALIDATE}"
        )

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
