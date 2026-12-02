import os
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import (
    create_access_token,
    get_current_user,
    get_system_settings_model,
    serialize_user,
)
from app.cache import invalidate, invalidate_prefix
from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import (
    ForgotPasswordIn,
    ResetPasswordIn,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserOut,
    UserProfileUpdateIn,
)
from app.seed import hash_password, verify_password
from app.services.email import send_password_reset_email, send_verification_email
from app.services.password_reset import (
    check_rate_limit,
    consume_reset_token_and_update_password,
    create_email_verification_token,
    create_password_reset_token,
    get_valid_reset_token,
    verify_email_token,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _get_client_ip(request: Request) -> str:
    """Resolve the client's IP address respecting reverse-proxy headers (e.g. Render)."""
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def resolve_base_url(request: Request) -> str:
    """Determine the public base URL for links sent in transactional emails."""
    if settings.APP_BASE_URL:
        return settings.APP_BASE_URL
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url:
        return render_url
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


@router.post(
    "/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED
)
def register_user(
    payload: UserCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Register a new player during the Registration Phase.
    Automatically returns a signed JWT session token.
    """
    sys_settings = get_system_settings_model(db)
    if not sys_settings.registration_open:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is currently closed by the League Administrator.",
        )

    username_clean = payload.efootball_username.strip()
    existing = (
        db.query(User)
        .filter(User.efootball_username == username_clean)
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this eFootball username already exists.",
        )

    if payload.email:
        existing_email = (
            db.query(User)
            .filter(func.lower(User.email) == payload.email)
            .first()
        )
        if existing_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An account with this email address already exists.",
            )

    new_user = User(
        name=payload.name.strip(),
        efootball_username=username_clean,
        email=payload.email,
        email_verified=False,
        email_verified_at=None,
        hashed_password=hash_password(payload.password),
        is_admin=False,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    invalidate("leaderboard")

    if new_user.email:
        raw_verify_token, _ = create_email_verification_token(db, new_user, new_user.email)
        verify_url = f"{resolve_base_url(request)}/verify-email?token={raw_verify_token}"
        background_tasks.add_task(
            send_verification_email,
            to_email=new_user.email,
            recipient_name=new_user.name,
            verify_url=verify_url,
            expire_minutes=settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES,
        )

    token = create_access_token({"sub": str(new_user.id)})
    return TokenResponse(
        access_token=token,
        user=serialize_user(db, new_user),
    )


@router.post("/login", response_model=TokenResponse)
def login_user(payload: UserLogin, db: Session = Depends(get_db)):
    """Authenticate an existing player or administrator and issue a JWT."""
    user = (
        db.query(User)
        .filter(User.efootball_username == payload.efootball_username.strip())
        .first()
    )
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid eFootball username or password.",
        )

    token = create_access_token({"sub": str(user.id)})
    return TokenResponse(
        access_token=token,
        user=serialize_user(db, user),
    )


@router.post("/forgot-password")
def forgot_password(
    payload: ForgotPasswordIn,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """
    Initiate password recovery for a registered email address.
    Always returns a generic confirmation message to prevent email enumeration.
    """
    client_ip = _get_client_ip(request)
    ip_allowed = check_rate_limit(f"forgot:ip:{client_ip}", max_requests=5, window_seconds=900)
    email_allowed = check_rate_limit(
        f"forgot:email:{payload.email}", max_requests=3, window_seconds=900
    )
    if not ip_allowed or not email_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset requests. Please wait a few minutes and try again.",
        )

    user = (
        db.query(User)
        .filter(func.lower(User.email) == payload.email)
        .first()
    )
    if user and user.email and user.email_verified:
        raw_token, _record = create_password_reset_token(db, user)
        base_url = resolve_base_url(request)
        reset_url = f"{base_url}/reset-password?token={raw_token}"
        background_tasks.add_task(
            send_password_reset_email,
            to_email=user.email,
            recipient_name=user.name,
            reset_url=reset_url,
            expire_minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES,
        )

    return {
        "detail": (
            "If an account with a verified email address matches, a password reset link "
            "has been sent. Please check your inbox and spam folder."
        )
    }


@router.get("/verify-email")
def verify_email_endpoint(
    request: Request,
    token: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Verify ownership of a user's registered email address via single-use token."""
    client_ip = _get_client_ip(request)
    if not check_rate_limit(f"verify_email:ip:{client_ip}", max_requests=20, window_seconds=900):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many verification attempts. Please try again later.",
        )

    ok, detail = verify_email_token(db, token)
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)
    return {"detail": detail}


@router.post("/verify-email/resend")
def resend_verification_email_endpoint(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Send a fresh email verification link to the authenticated user's email address."""
    if not current_user.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please add an email address in Edit Profile before requesting verification.",
        )
    if current_user.email_verified:
        return {"detail": "Your email address is already verified."}

    client_ip = _get_client_ip(request)
    ip_ok = check_rate_limit(f"resend_verify:ip:{client_ip}", max_requests=5, window_seconds=900)
    user_ok = check_rate_limit(f"resend_verify:user:{current_user.id}", max_requests=3, window_seconds=900)
    if not ip_ok or not user_ok:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many verification email requests. Please wait a few minutes and try again.",
        )

    raw_token, _ = create_email_verification_token(db, current_user, current_user.email)
    verify_url = f"{resolve_base_url(request)}/verify-email?token={raw_token}"
    background_tasks.add_task(
        send_verification_email,
        to_email=current_user.email,
        recipient_name=current_user.name,
        verify_url=verify_url,
        expire_minutes=settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES,
    )
    return {
        "detail": "Verification email sent! Please check your inbox and spam folder."
    }


@router.get("/reset-password/validate")
def validate_reset_token_endpoint(
    request: Request,
    token: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Verify whether a password reset token is valid, unused, and unexpired."""
    client_ip = _get_client_ip(request)
    if not check_rate_limit(f"reset_validate:ip:{client_ip}", max_requests=20, window_seconds=900):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many verification attempts. Please try again later.",
        )

    record = get_valid_reset_token(db, token)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is invalid, expired, or has already been used.",
        )
    return {"valid": True}


@router.post("/reset-password")
def reset_password_endpoint(
    payload: ResetPasswordIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """Validate reset token, enforce password matching & policy, and update user password."""
    client_ip = _get_client_ip(request)
    if not check_rate_limit(f"reset_submit:ip:{client_ip}", max_requests=10, window_seconds=900):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many password reset attempts. Please try again later.",
        )

    if payload.new_password != payload.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password and confirm password do not match.",
        )

    success = consume_reset_token_and_update_password(
        db, payload.token, payload.new_password
    )
    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is invalid, expired, or has already been used.",
        )

    return {
        "detail": "Your password has been reset successfully. You can now sign in with your new password."
    }


@router.get("/me", response_model=UserOut)
def get_me(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Return the authenticated user's profile and assigned team metadata."""
    return serialize_user(db, current_user)


@router.put("/me", response_model=UserOut)
def update_me(
    payload: UserProfileUpdateIn,
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update the authenticated user's display name, eFootball username, and/or email."""
    has_email_field = "email" in payload.model_fields_set
    if (
        payload.name is None
        and payload.efootball_username is None
        and not has_email_field
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide at least one field to update.",
        )

    if payload.efootball_username is not None:
        existing = (
            db.query(User)
            .filter(
                User.efootball_username == payload.efootball_username,
                User.id != current_user.id,
            )
            .first()
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An account with this eFootball username already exists.",
            )
        current_user.efootball_username = payload.efootball_username

    if payload.name is not None:
        current_user.name = payload.name

    email_changed_to_nonempty = False
    if has_email_field:
        current_normalized = (current_user.email or "").lower() or None
        if payload.email != current_normalized:
            if payload.email is not None:
                existing_email = (
                    db.query(User)
                    .filter(
                        func.lower(User.email) == payload.email,
                        User.id != current_user.id,
                    )
                    .first()
                )
                if existing_email:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="An account with this email address already exists.",
                    )
                email_changed_to_nonempty = True
            current_user.email = payload.email
            current_user.email_verified = False
            current_user.email_verified_at = None

    db.commit()
    db.refresh(current_user)
    invalidate("leaderboard")
    invalidate_prefix("matches:", "my_current:")

    if email_changed_to_nonempty and current_user.email:
        raw_token, _ = create_email_verification_token(db, current_user, current_user.email)
        verify_url = f"{resolve_base_url(request)}/verify-email?token={raw_token}"
        background_tasks.add_task(
            send_verification_email,
            to_email=current_user.email,
            recipient_name=current_user.name,
            verify_url=verify_url,
            expire_minutes=settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES,
        )

    return serialize_user(db, current_user)

