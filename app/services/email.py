from email.message import EmailMessage
import html
import json
import logging
import smtplib
import ssl
import urllib.error
import urllib.request

from app.config import settings

logger = logging.getLogger(__name__)


def build_password_reset_email_content(
    recipient_name: str, reset_url: str, expire_minutes: int
) -> tuple[str, str, str]:
    """Build subject, plain-text body, and HTML body for the password reset email."""
    subject = "Reset Your Password — 2v2 eFootball League"
    safe_name = html.escape(recipient_name or "Player")
    safe_url = html.escape(reset_url, quote=True)

    text_body = (
        f"Hi {recipient_name or 'Player'},\n\n"
        "We received a request to reset the password for your 2v2 eFootball League account.\n\n"
        f"Click the link below to choose a new password:\n{reset_url}\n\n"
        f"This password reset link will expire in {expire_minutes} minutes and can only be used once.\n\n"
        "If you did not request a password reset, you can safely ignore this email—your password will remain unchanged.\n\n"
        "— 2v2 eFootball League"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(subject)}</title>
</head>
<body style="margin:0;padding:24px;background-color:#070b19;color:#f3f4f6;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background-color:#111827;border:1px solid #1e293b;border-radius:16px;overflow:hidden;">
    <tr>
      <td style="padding:32px 28px;">
        <div style="display:inline-block;padding:8px 12px;border-radius:10px;background-color:#10b981;color:#020617;font-weight:800;font-size:15px;letter-spacing:-0.02em;margin-bottom:18px;">
          2v2 eFootball League
        </div>
        <h1 style="margin:0 0 12px 0;font-size:22px;font-weight:700;color:#ffffff;">Password Reset Request</h1>
        <p style="margin:0 0 16px 0;font-size:14px;line-height:1.6;color:#cbd5e1;">
          Hi {safe_name}, we received a request to reset the password for your 2v2 eFootball League account.
        </p>
        <p style="margin:0 0 24px 0;font-size:14px;line-height:1.6;color:#cbd5e1;">
          Click the button below to open the password reset page and set a new password:
        </p>
        <div style="text-align:center;margin:28px 0;">
          <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
             style="display:inline-block;padding:13px 28px;background-color:#10b981;color:#020617;font-weight:700;font-size:14px;text-decoration:none;border-radius:12px;">
            Reset Password
          </a>
        </div>
        <p style="margin:0 0 12px 0;font-size:13px;line-height:1.5;color:#94a3b8;">
          <strong style="color:#e2e8f0;">Expiration:</strong> This reset link expires in
          <strong style="color:#10b981;">{expire_minutes} minutes</strong> and can only be used once.
        </p>
        <p style="margin:0 0 18px 0;font-size:12px;line-height:1.5;color:#64748b;word-break:break-all;">
          If the button above does not work, copy and paste this URL into a new browser tab:<br />
          <a href="{safe_url}" target="_blank" rel="noopener noreferrer" style="color:#34d399;">{safe_url}</a>
        </p>
        <hr style="border:none;border-top:1px solid #1e293b;margin:20px 0;" />
        <p style="margin:0;font-size:12px;line-height:1.5;color:#64748b;">
          If you did not request a password reset, you can safely ignore this email.
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, text_body, html_body


def send_email(to_email: str, subject: str, text_body: str, html_body: str) -> bool:
    """
    Send an email via configured SMTP server or Resend HTTPS API.
    Returns True if delivered, False if unconfigured or delivery failed.
    Never logs sensitive tokens or credentials.
    """
    from_email = settings.SMTP_FROM_EMAIL or settings.SMTP_USERNAME

    if settings.SMTP_HOST and from_email:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = (
            f"{settings.SMTP_FROM_NAME} <{from_email}>"
            if settings.SMTP_FROM_NAME
            else from_email
        )
        msg["To"] = to_email
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

        context = ssl.create_default_context()
        try:
            if settings.SMTP_USE_SSL:
                with smtplib.SMTP_SSL(
                    settings.SMTP_HOST, settings.SMTP_PORT, timeout=15, context=context
                ) as server:
                    if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                        server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(
                    settings.SMTP_HOST, settings.SMTP_PORT, timeout=15
                ) as server:
                    if settings.SMTP_USE_TLS:
                        server.ehlo()
                        server.starttls(context=context)
                        server.ehlo()
                    if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                        server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                    server.send_message(msg)
            return True
        except Exception as exc:
            logger.error("SMTP email delivery failed: %s", type(exc).__name__)
            return False

    if settings.RESEND_API_KEY and from_email:
        payload = json.dumps(
            {
                "from": (
                    f"{settings.SMTP_FROM_NAME} <{from_email}>"
                    if settings.SMTP_FROM_NAME
                    else from_email
                ),
                "to": [to_email],
                "subject": subject,
                "text": text_body,
                "html": html_body,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=payload,
            headers={
                "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return 200 <= resp.status < 300
        except urllib.error.URLError as exc:
            logger.error("Resend email delivery failed: %s", type(exc).__name__)
            return False

    logger.warning(
        "Password reset email not sent because neither SMTP nor RESEND_API_KEY is configured."
    )
    return False


def build_email_verification_content(
    recipient_name: str, verify_url: str, expire_minutes: int
) -> tuple[str, str, str]:
    """Build subject, plain-text body, and HTML body for email address verification."""
    subject = "Verify Your Email Address — 2v2 eFootball League"
    safe_name = html.escape(recipient_name or "Player")
    safe_url = html.escape(verify_url, quote=True)
    expire_label = (
        f"{expire_minutes // 60} hours"
        if expire_minutes >= 120 and expire_minutes % 60 == 0
        else f"{expire_minutes} minutes"
    )

    text_body = (
        f"Hi {recipient_name or 'Player'},\n\n"
        "Please verify your email address for your 2v2 eFootball League account so you can use "
        "self-service password recovery if you ever forget your password.\n\n"
        f"Click the link below to verify your email:\n{verify_url}\n\n"
        f"This verification link will expire in {expire_label} and can only be used once.\n\n"
        "If you did not add this email address, you can safely ignore this message.\n\n"
        "— 2v2 eFootball League"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(subject)}</title>
</head>
<body style="margin:0;padding:24px;background-color:#070b19;color:#f3f4f6;font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;margin:0 auto;background-color:#111827;border:1px solid #1e293b;border-radius:16px;overflow:hidden;">
    <tr>
      <td style="padding:32px 28px;">
        <div style="display:inline-block;padding:8px 12px;border-radius:10px;background-color:#10b981;color:#020617;font-weight:800;font-size:15px;letter-spacing:-0.02em;margin-bottom:18px;">
          2v2 eFootball League
        </div>
        <h1 style="margin:0 0 12px 0;font-size:22px;font-weight:700;color:#ffffff;">Verify Your Email Address</h1>
        <p style="margin:0 0 16px 0;font-size:14px;line-height:1.6;color:#cbd5e1;">
          Hi {safe_name}, verify this email address to enable secure password recovery on your 2v2 eFootball League account.
        </p>
        <div style="text-align:center;margin:28px 0;">
          <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
             style="display:inline-block;padding:13px 28px;background-color:#10b981;color:#020617;font-weight:700;font-size:14px;text-decoration:none;border-radius:12px;">
            Verify Email Address
          </a>
        </div>
        <p style="margin:0 0 12px 0;font-size:13px;line-height:1.5;color:#94a3b8;">
          <strong style="color:#e2e8f0;">Expiration:</strong> This link expires in
          <strong style="color:#10b981;">{expire_label}</strong> and can only be used once.
        </p>
        <p style="margin:0 0 18px 0;font-size:12px;line-height:1.5;color:#64748b;word-break:break-all;">
          If the button above does not work, copy and paste this URL into your browser:<br />
          <a href="{safe_url}" target="_blank" rel="noopener noreferrer" style="color:#34d399;">{safe_url}</a>
        </p>
        <hr style="border:none;border-top:1px solid #1e293b;margin:20px 0;" />
        <p style="margin:0;font-size:12px;line-height:1.5;color:#64748b;">
          If you did not associate this email with an account, you can safely ignore this message.
        </p>
      </td>
    </tr>
  </table>
</body>
</html>"""

    return subject, text_body, html_body


def send_password_reset_email(
    to_email: str, recipient_name: str, reset_url: str, expire_minutes: int
) -> bool:
    """Format and dispatch a password reset email."""
    subject, text_body, html_body = build_password_reset_email_content(
        recipient_name=recipient_name,
        reset_url=reset_url,
        expire_minutes=expire_minutes,
    )
    return send_email(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def send_verification_email(
    to_email: str, recipient_name: str, verify_url: str, expire_minutes: int
) -> bool:
    """Format and dispatch an email address verification message."""
    subject, text_body, html_body = build_email_verification_content(
        recipient_name=recipient_name,
        verify_url=verify_url,
        expire_minutes=expire_minutes,
    )
    return send_email(
        to_email=to_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )
