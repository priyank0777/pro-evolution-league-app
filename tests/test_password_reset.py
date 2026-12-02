from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database import Base
from app.models import EmailVerificationToken, PasswordResetToken, SystemSetting, User
from app.schemas import ForgotPasswordIn, ResetPasswordIn, UserCreate
from app.seed import hash_password, verify_password
from app.services.email import (
    build_email_verification_content,
    build_password_reset_email_content,
    send_password_reset_email,
)
from app.services.password_reset import (
    check_rate_limit,
    clear_rate_limits,
    consume_reset_token_and_update_password,
    create_email_verification_token,
    create_password_reset_token,
    get_valid_reset_token,
    hash_reset_token,
    verify_email_token,
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_json(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            data = json.loads(raw)
        except Exception:
            data = raw
        return err.code, data


def _http_text(url: str):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read().decode("utf-8")


class PasswordResetUnitTests(unittest.TestCase):
    def setUp(self):
        clear_rate_limits()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "unit_test.db"
        self.engine = create_engine(
            f"sqlite:///{self.db_path}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(bind=self.engine)
        Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.db = Session()

        self.user = User(
            name="Test Striker",
            efootball_username="test_striker",
            email="striker@example.com",
            hashed_password=hash_password("OldPass123"),
            is_admin=False,
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self.tmp_dir.cleanup()

    def test_token_is_hashed_and_single_use(self):
        raw_token, record = create_password_reset_token(self.db, self.user)
        self.assertNotEqual(raw_token, record.token_hash)
        self.assertEqual(record.token_hash, hash_reset_token(raw_token))
        self.assertIsNone(record.used_at)

        self.assertIsNotNone(get_valid_reset_token(self.db, raw_token))
        self.assertIsNone(get_valid_reset_token(self.db, "invalid_token_value_123456"))

        updated = consume_reset_token_and_update_password(
            self.db, raw_token, "NewStrongPass9"
        )
        self.assertTrue(updated)
        self.db.refresh(self.user)
        self.db.refresh(record)

        self.assertIsNotNone(record.used_at)
        self.assertTrue(verify_password("NewStrongPass9", self.user.hashed_password))
        self.assertFalse(verify_password("OldPass123", self.user.hashed_password))

        # Reuse must fail
        self.assertIsNone(get_valid_reset_token(self.db, raw_token))
        self.assertFalse(
            consume_reset_token_and_update_password(
                self.db, raw_token, "AnotherPass99"
            )
        )

    def test_expired_token_is_rejected(self):
        raw_token, record = create_password_reset_token(self.db, self.user)
        record.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.db.commit()

        self.assertIsNone(get_valid_reset_token(self.db, raw_token))
        self.assertFalse(
            consume_reset_token_and_update_password(
                self.db, raw_token, "NewStrongPass9"
            )
        )

    def test_email_content_and_smtp_dispatch_mock(self):
        reset_url = "https://league.example.com/reset-password?token=abc123token"
        subject, text_body, html_body = build_password_reset_email_content(
            "Test Striker", reset_url, 30
        )
        self.assertIn("Reset Your Password", subject)
        self.assertIn(reset_url, text_body)
        self.assertIn("30 minutes", text_body)
        self.assertIn('target="_blank"', html_body)
        self.assertIn(reset_url, html_body)

        with patch("app.services.email.settings") as mock_settings, patch(
            "app.services.email.smtplib.SMTP"
        ) as mock_smtp:
            mock_settings.SMTP_HOST = "smtp.example.com"
            mock_settings.SMTP_PORT = 587
            mock_settings.SMTP_USERNAME = "noreply@example.com"
            mock_settings.SMTP_PASSWORD = "app-password"
            mock_settings.SMTP_FROM_EMAIL = "noreply@example.com"
            mock_settings.SMTP_FROM_NAME = "2v2 eFootball League"
            mock_settings.SMTP_USE_TLS = True
            mock_settings.SMTP_USE_SSL = False
            mock_settings.RESEND_API_KEY = ""

            sent = send_password_reset_email(
                "striker@example.com", "Test Striker", reset_url, 30
            )
            self.assertTrue(sent)
            mock_smtp.return_value.__enter__.return_value.send_message.assert_called_once()

    def test_schema_validation_and_rate_limit(self):
        with self.assertRaises(ValueError):
            ForgotPasswordIn(email="not-an-email")
        valid_forgot = ForgotPasswordIn(email="  Player@Example.COM ")
        self.assertEqual(valid_forgot.email, "player@example.com")

        with self.assertRaises(ValueError):
            ResetPasswordIn(
                token="x" * 32, new_password="short", confirm_password="short"
            )
        with self.assertRaises(ValueError):
            ResetPasswordIn(
                token="x" * 32,
                new_password="onlyletters",
                confirm_password="onlyletters",
            )

        self.assertTrue(check_rate_limit("test:bucket", 2, 60))
        self.assertTrue(check_rate_limit("test:bucket", 2, 60))
        self.assertFalse(check_rate_limit("test:bucket", 2, 60))

    def test_email_verification_token_lifecycle(self):
        raw_vtok, vrec = create_email_verification_token(
            self.db, self.user, self.user.email
        )
        self.assertNotEqual(raw_vtok, vrec.token_hash)
        self.assertEqual(vrec.token_hash, hash_reset_token(raw_vtok))
        self.assertFalse(self.user.email_verified)

        # Verification email template check
        subj, txt, htm = build_email_verification_content(
            "Test Striker", f"https://league.example.com/verify-email?token={raw_vtok}", 1440
        )
        self.assertIn("Verify Your Email", subj)
        self.assertIn("24 hours", txt)
        self.assertIn('target="_blank"', htm)

        # Valid verification marks user verified and consumes token
        ok, _ = verify_email_token(self.db, raw_vtok)
        self.assertTrue(ok)
        self.db.refresh(self.user)
        self.assertTrue(self.user.email_verified)
        self.assertIsNotNone(self.user.email_verified_at)

        # Reuse fails
        ok_reuse, _ = verify_email_token(self.db, raw_vtok)
        self.assertFalse(ok_reuse)

        # Token bound to old email fails if user changed email before verifying
        raw_old, _ = create_email_verification_token(
            self.db, self.user, "old_addr@example.com"
        )
        self.user.email = "new_addr@example.com"
        self.db.commit()
        ok_mismatch, _ = verify_email_token(self.db, raw_old)
        self.assertFalse(ok_mismatch)


class PasswordResetIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp_dir.name) / "integration_test.db"

        # Pre-create a legacy users table WITHOUT email/verification columns and insert a legacy user
        legacy_engine = create_engine(f"sqlite:///{cls.db_path}")
        legacy_hash = hash_password("LegacyPass1")
        with legacy_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE users (
                        id INTEGER PRIMARY KEY,
                        name VARCHAR(100) NOT NULL,
                        efootball_username VARCHAR(100) NOT NULL UNIQUE,
                        hashed_password VARCHAR(255) NOT NULL,
                        is_admin BOOLEAN NOT NULL DEFAULT 0,
                        created_at DATETIME NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO users (name, efootball_username, hashed_password, is_admin, created_at)
                    VALUES ('Legacy Player', 'legacy_player', :pw, 0, :dt)
                    """
                ),
                {"pw": legacy_hash, "dt": datetime.now(timezone.utc).isoformat()},
            )
        legacy_engine.dispose()

        cls.port = _find_free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{cls.db_path}"
        env["APP_BASE_URL"] = cls.base_url

        cls.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        # Wait for health endpoint
        deadline = time.time() + 15
        healthy = False
        while time.time() < deadline:
            try:
                status_code, data = _http_json(f"{cls.base_url}/api/health")
                if status_code == 200 and data.get("status") == "ok":
                    healthy = True
                    break
            except Exception:
                time.sleep(0.25)
        if not healthy:
            cls.proc.terminate()
            out = cls.proc.stdout.read() if cls.proc.stdout else ""
            raise RuntimeError(f"Server failed to start for integration tests:\n{out}")

    @classmethod
    def tearDownClass(cls):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(cls.proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=5)
        if cls.proc.stdout:
            cls.proc.stdout.close()
        cls.tmp_dir.cleanup()

    def test_end_to_end_http_workflow(self):
        # 1. Verify legacy users table migration added email + verification columns and token tables
        engine = create_engine(f"sqlite:///{self.db_path}")
        inspector = inspect(engine)
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        self.assertIn("email", user_cols)
        self.assertIn("email_verified", user_cols)
        self.assertIn("email_verified_at", user_cols)
        self.assertIn("password_reset_tokens", inspector.get_table_names())
        self.assertIn("email_verification_tokens", inspector.get_table_names())

        # Legacy user still logs in seamlessly with username + existing password
        status_code, legacy_login = _http_json(
            f"{self.base_url}/api/auth/login",
            method="POST",
            payload={"efootball_username": "legacy_player", "password": "LegacyPass1"},
        )
        self.assertEqual(status_code, 200)
        self.assertIsNone(legacy_login["user"]["email"])
        self.assertFalse(legacy_login["user"]["email_verified"])
        legacy_user_id = legacy_login["user"]["id"]

        # 2. Verify dedicated SPA routes return 200 HTML
        for route in ["/", "/forgot-password", "/reset-password?token=dummy", "/verify-email?token=dummy"]:
            status_code, html_body = _http_text(f"{self.base_url}{route}")
            self.assertEqual(status_code, 200)
            self.assertIn("view-forgot-password", html_body)
            self.assertIn("view-reset-password", html_body)
            self.assertIn("view-verify-email", html_body)

        # 3. Register a new user with email (starts unverified)
        status_code, reg_data = _http_json(
            f"{self.base_url}/api/auth/register",
            method="POST",
            payload={
                "name": "Alex Rivera",
                "efootball_username": "alex_e2e",
                "email": "Alex.E2E@Example.COM",
                "password": "OldPassword1",
            },
        )
        self.assertEqual(status_code, 201)
        self.assertEqual(reg_data["user"]["email"], "alex.e2e@example.com")
        self.assertFalse(reg_data["user"]["email_verified"])

        # Duplicate email registration must fail
        status_code, _ = _http_json(
            f"{self.base_url}/api/auth/register",
            method="POST",
            payload={
                "name": "Other User",
                "efootball_username": "other_e2e",
                "email": "alex.e2e@example.com",
                "password": "OldPassword1",
            },
        )
        self.assertEqual(status_code, 400)

        # 4. Generic response for unregistered email AND unverified email (no enumeration, no token created)
        status_code, unknown_resp = _http_json(
            f"{self.base_url}/api/auth/forgot-password",
            method="POST",
            payload={"email": "nobody@example.com"},
        )
        self.assertEqual(status_code, 200)

        status_code, unverified_resp = _http_json(
            f"{self.base_url}/api/auth/forgot-password",
            method="POST",
            payload={"email": "alex.e2e@example.com"},
        )
        self.assertEqual(status_code, 200)
        self.assertEqual(unknown_resp["detail"], unverified_resp["detail"])

        Session = sessionmaker(bind=engine)
        db = Session()
        try:
            user = db.query(User).filter(User.email == "alex.e2e@example.com").first()
            self.assertIsNotNone(user)
            # Unverified email must NOT produce a reset token
            self.assertEqual(
                db.query(PasswordResetToken)
                .filter(PasswordResetToken.user_id == user.id)
                .count(),
                0,
            )
            # Verify ownership of alex's email via /api/auth/verify-email
            raw_verify_tok, _ = create_email_verification_token(db, user, user.email)
        finally:
            db.close()

        status_code, verify_resp = _http_json(
            f"{self.base_url}/api/auth/verify-email?token={urllib.parse.quote(raw_verify_tok)}"
        )
        self.assertEqual(status_code, 200)

        # 5. Now that email is verified, request reset -> identical generic response & hashed token stored
        status_code, known_resp = _http_json(
            f"{self.base_url}/api/auth/forgot-password",
            method="POST",
            payload={"email": "alex.e2e@example.com"},
        )
        self.assertEqual(status_code, 200)
        self.assertEqual(unknown_resp["detail"], known_resp["detail"])

        db = Session()
        try:
            user = db.query(User).filter(User.email == "alex.e2e@example.com").first()
            self.assertTrue(user.email_verified)
            tokens = (
                db.query(PasswordResetToken)
                .filter(PasswordResetToken.user_id == user.id)
                .all()
            )
            self.assertEqual(len(tokens), 1)
            self.assertEqual(len(tokens[0].token_hash), 64)
            self.assertIsNone(tokens[0].used_at)

            # Create a deterministic raw token row to simulate clicking email link
            raw_token, _ = create_password_reset_token(db, user)
        finally:
            db.close()

        # 6. Validate token endpoint
        status_code, val_resp = _http_json(
            f"{self.base_url}/api/auth/reset-password/validate?token={urllib.parse.quote(raw_token)}"
        )
        self.assertEqual(status_code, 200)
        self.assertTrue(val_resp["valid"])

        # 7. Mismatch passwords rejected
        status_code, mismatch_resp = _http_json(
            f"{self.base_url}/api/auth/reset-password",
            method="POST",
            payload={
                "token": raw_token,
                "new_password": "NewPassword99",
                "confirm_password": "DifferentPassword99",
            },
        )
        self.assertEqual(status_code, 400)

        # 8. Successful password reset
        status_code, reset_resp = _http_json(
            f"{self.base_url}/api/auth/reset-password",
            method="POST",
            payload={
                "token": raw_token,
                "new_password": "NewPassword99",
                "confirm_password": "NewPassword99",
            },
        )
        self.assertEqual(status_code, 200)

        # 9. Token cannot be reused
        status_code, reuse_val = _http_json(
            f"{self.base_url}/api/auth/reset-password/validate?token={urllib.parse.quote(raw_token)}"
        )
        self.assertEqual(status_code, 400)
        status_code, reuse_post = _http_json(
            f"{self.base_url}/api/auth/reset-password",
            method="POST",
            payload={
                "token": raw_token,
                "new_password": "AnotherPassword99",
                "confirm_password": "AnotherPassword99",
            },
        )
        self.assertEqual(status_code, 400)

        # 10. Old password rejected, new password succeeds
        status_code, _ = _http_json(
            f"{self.base_url}/api/auth/login",
            method="POST",
            payload={
                "efootball_username": "alex_e2e",
                "password": "OldPassword1",
            },
        )
        self.assertEqual(status_code, 401)

        status_code, login_resp = _http_json(
            f"{self.base_url}/api/auth/login",
            method="POST",
            payload={
                "efootball_username": "alex_e2e",
                "password": "NewPassword99",
            },
        )
        self.assertEqual(status_code, 200)
        self.assertIn("access_token", login_resp)

        # Update email via PUT /api/auth/me resets email_verified to False
        status_code, me_resp = _http_json(
            f"{self.base_url}/api/auth/me",
            method="PUT",
            payload={"email": "Updated.Alex@Example.com"},
            headers={"Authorization": f"Bearer {login_resp['access_token']}"},
        )
        self.assertEqual(status_code, 200)
        self.assertEqual(me_resp["email"], "updated.alex@example.com")
        self.assertFalse(me_resp["email_verified"])

        # Resend verification email endpoint
        status_code, resend_resp = _http_json(
            f"{self.base_url}/api/auth/verify-email/resend",
            method="POST",
            headers={"Authorization": f"Bearer {login_resp['access_token']}"},
        )
        self.assertEqual(status_code, 200)

        # Admin-assisted recovery link for legacy user without email
        status_code, admin_login = _http_json(
            f"{self.base_url}/api/auth/login",
            method="POST",
            payload={
                "efootball_username": "admin_efootball",
                "password": "AdminPassword123!",
            },
        )
        self.assertEqual(status_code, 200)
        status_code, rec_resp = _http_json(
            f"{self.base_url}/api/admin/users/{legacy_user_id}/recovery-link",
            method="POST",
            headers={"Authorization": f"Bearer {admin_login['access_token']}"},
        )
        self.assertEqual(status_code, 200)
        self.assertIn("/reset-password?token=", rec_resp["recovery_url"])
        legacy_token = rec_resp["recovery_url"].split("token=")[1]

        status_code, _ = _http_json(
            f"{self.base_url}/api/auth/reset-password",
            method="POST",
            payload={
                "token": legacy_token,
                "new_password": "LegacyNewPass9",
                "confirm_password": "LegacyNewPass9",
            },
        )
        self.assertEqual(status_code, 200)
        status_code, _ = _http_json(
            f"{self.base_url}/api/auth/login",
            method="POST",
            payload={
                "efootball_username": "legacy_player",
                "password": "LegacyNewPass9",
            },
        )
        self.assertEqual(status_code, 200)

        # 11. Rate limiting triggers 429 on repeated forgot-password calls from same IP
        got_429 = False
        for i in range(6):
            code, _ = _http_json(
                f"{self.base_url}/api/auth/forgot-password",
                method="POST",
                payload={"email": f"ratelimit{i}@example.com"},
            )
            if code == 429:
                got_429 = True
                break
        self.assertTrue(got_429)
        engine.dispose()


if __name__ == "__main__":
    unittest.main(verbosity=2)
