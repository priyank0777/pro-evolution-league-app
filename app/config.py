import os
from dotenv import load_dotenv

load_dotenv()


class Settings:
    """Application configuration loaded from environment variables."""

    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./efootball_league.db")
    JWT_SECRET_KEY: str = os.getenv(
        "JWT_SECRET_KEY", "super-secret-efootball-2v2-jwt-key-change-in-production"
    )
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440")
    )

    ADMIN_NAME: str = os.getenv("ADMIN_NAME", "League Commissioner")
    ADMIN_EFOOTBALL_USERNAME: str = os.getenv(
        "ADMIN_EFOOTBALL_USERNAME", "admin_efootball"
    )
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "AdminPassword123!")
    ADMIN_EMAIL: str = os.getenv("ADMIN_EMAIL", "").strip().lower()

    # Password Reset & Email Configuration
    APP_BASE_URL: str = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("PASSWORD_RESET_TOKEN_EXPIRE_MINUTES", "30")
    )
    EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES", "1440")
    )
    SMTP_HOST: str = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USERNAME: str = os.getenv("SMTP_USERNAME", "").strip()
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM_EMAIL: str = os.getenv("SMTP_FROM_EMAIL", "").strip()
    SMTP_FROM_NAME: str = os.getenv("SMTP_FROM_NAME", "2v2 eFootball League").strip()
    SMTP_USE_TLS: bool = os.getenv("SMTP_USE_TLS", "true").lower() in (
        "true",
        "1",
        "yes",
    )
    SMTP_USE_SSL: bool = os.getenv("SMTP_USE_SSL", "false").lower() in (
        "true",
        "1",
        "yes",
    )
    RESEND_API_KEY: str = os.getenv("RESEND_API_KEY", "").strip()


settings = Settings()

