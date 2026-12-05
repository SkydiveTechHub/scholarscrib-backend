from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request

from app.core.config import settings
from app.core.errors import ApiError, unauthorized
from app.core.security import decode_token, read_bearer
from app.core.timeutil import as_utc, utcnow
from app.database.db import AnSession
from app.database.models import Admin
from app.database.repositories.admin import admins_repository
from app.database.repositories.identity import devices_repository, users_repository
from app.domain import DEVICE_TOUCH_SECONDS, TIER_DISPLAY, can, entitlement_denial
from app.services.auth.rules import is_session_revoked
from app.services.billing.catalog import (
    can_gate,
    catalog_is_empty,
    required_tier_for_gate,
)
from app.services.product_events import capture, note_user_active


@dataclass
class StudentPrincipal:
    id: str
    email: str | None
    tier: str
    device_id: str | None
    class_level: str | None
    track: str | None
    state: str | None
    first_name: str | None
    last_name: str | None
    image: str | None
    has_password: bool
    issued_at: int | None
    email_verified: datetime | None


@dataclass
class TutorPrincipal:
    id: str
    email: str | None
    device_id: str | None
    state: str | None
    first_name: str | None
    last_name: str | None
    image: str | None
    has_password: bool
    issued_at: int | None
    email_verified: datetime | None


def _student_token(request: Request) -> str | None:
    return read_bearer(request.headers.get("authorization")) or request.cookies.get(
        "scholarscrib.session"
    )


def _tutor_token(request: Request) -> str | None:
    return read_bearer(request.headers.get("authorization")) or request.cookies.get(
        "scholarscrib.tutor-session"
    )


async def optional_student(
    request: Request, session: AnSession
) -> StudentPrincipal | None:
    raw = _student_token(request)
    if not raw:
        return None
    claims = decode_token(raw, settings.auth_secret)
    if not claims or not claims.get("sub"):
        return None
    user = await users_repository.by_id(session, claims["sub"])
    if user is None or user.role != "STUDENT":
        return None
    issued = claims.get("sessionStartedAt") or claims.get("iat")
    if is_session_revoked(user.is_active, user.sessions_valid_from, issued):
        return None
    device_id = claims.get("deviceId")
    if device_id:
        device = await devices_repository.by_id(session, device_id)
        if device is None or device.revoked_at is not None or device.user_id != user.id:
            return None
        if (
            utcnow() - as_utc(device.last_seen_at)
        ).total_seconds() >= DEVICE_TOUCH_SECONDS:
            device.last_seen_at = utcnow()
    return StudentPrincipal(
        id=user.id,
        email=user.email,
        tier="PREMIUM" if settings.free_access else user.tier,
        device_id=device_id,
        class_level=user.class_level,
        track=user.track,
        state=user.state,
        first_name=user.first_name,
        last_name=user.last_name,
        image=user.image,
        has_password=bool(user.password_hash),
        issued_at=issued,
        email_verified=user.email_verified,
    )


async def require_student(request: Request, session: AnSession) -> StudentPrincipal:
    student = await optional_student(request, session)
    if student is None:
        raise unauthorized()
    note_user_active(student.id)
    return student


def require_feature(feature: str):
    async def checker(
        request: Request,
        session: AnSession,
        student: Annotated[StudentPrincipal, Depends(require_student)],
    ) -> StudentPrincipal:
        tier = student.tier
        allowed = await can_gate(session, tier, feature)
        if not allowed:
            fresh = await users_repository.by_id(session, student.id)
            tier = fresh.tier if fresh else tier
            allowed = await can_gate(session, tier, feature)
        if allowed:
            # Always sync principal — JWT tier can lag a paid upgrade.
            student.tier = tier
            return student
        # Static domain.ENTITLEMENTS only when the DB catalog has no plans.
        # Never override an explicit catalog denial (can_gate False with rows).
        if await catalog_is_empty(session) and can(tier, feature):
            student.tier = tier
            return student
        try:
            required = await required_tier_for_gate(session, feature)
        except Exception:
            required = entitlement_denial(feature)["requiredTier"]
        denial = {
            "error": (
                f"This feature is part of {TIER_DISPLAY.get(required, required)}."
            ),
            "requiredTier": required,
            "feature": feature,
        }
        capture(
            student.id,
            "billing_entitlement_blocked",
            {
                "feature": feature,
                "required_plan": denial["requiredTier"],
                "plan_code": tier.lower(),
                "source": "gate",
            },
        )
        raise ApiError(
            403,
            str(denial["error"]),
            requiredTier=denial["requiredTier"],
            feature=feature,
        )

    return checker


async def optional_tutor(request: Request, session: AnSession) -> TutorPrincipal | None:
    raw = _tutor_token(request)
    if not raw:
        return None
    claims = decode_token(raw, settings.tutor_auth_secret)
    if not claims or not claims.get("sub"):
        return None
    user = await users_repository.by_id(session, claims["sub"])
    if user is None or user.role != "TUTOR":
        return None
    issued = claims.get("sessionStartedAt") or claims.get("iat")
    if is_session_revoked(user.is_active, user.sessions_valid_from, issued):
        return None
    device_id = claims.get("deviceId")
    if device_id:
        device = await devices_repository.by_id(session, device_id)
        if device is None or device.revoked_at is not None or device.user_id != user.id:
            return None
        if (
            utcnow() - as_utc(device.last_seen_at)
        ).total_seconds() >= DEVICE_TOUCH_SECONDS:
            device.last_seen_at = utcnow()
    return TutorPrincipal(
        id=user.id,
        email=user.email,
        device_id=device_id,
        state=user.state,
        first_name=user.first_name,
        last_name=user.last_name,
        image=user.image,
        has_password=bool(user.password_hash),
        issued_at=issued,
        email_verified=user.email_verified,
    )


async def require_tutor(request: Request, session: AnSession) -> TutorPrincipal:
    tutor = await optional_tutor(request, session)
    if tutor is None:
        raise unauthorized()
    note_user_active(tutor.id)
    return tutor


async def require_admin(request: Request, session: AnSession) -> Admin:
    raw = read_bearer(request.headers.get("authorization")) or request.cookies.get(
        "scholarscrib.admin-session"
    )
    claims = decode_token(raw, settings.admin_auth_secret) if raw else None
    if not claims or not claims.get("sub"):
        raise unauthorized()
    admin = await admins_repository.by_id(session, claims["sub"])
    if admin is None or not admin.is_active:
        raise unauthorized()
    if is_session_revoked(True, admin.sessions_valid_from, claims.get("iat")):
        raise unauthorized()
    return admin


async def require_super_admin(admin: Annotated[Admin, Depends(require_admin)]) -> Admin:
    if not admin.is_owner:
        raise ApiError(403, "Owner access required")
    return admin


async def library_student(request: Request, session: AnSession) -> StudentPrincipal:
    """Library accepts a decoded token without the full profile refresh."""
    raw = _student_token(request)
    claims = decode_token(raw, settings.auth_secret) if raw else None
    if not claims or not claims.get("sub"):
        raise unauthorized()
    profile = claims.get("profile") or {}
    user = await users_repository.by_id(session, claims["sub"])
    return StudentPrincipal(
        id=claims["sub"],
        email=user.email if user else None,
        tier=profile.get("tier") or (user.tier if user else "FREEMIUM"),
        device_id=claims.get("deviceId"),
        class_level=user.class_level if user else profile.get("classLevel"),
        # The token is minted at login, so its track goes stale when the student
        # changes track; the shelf must follow the stored one.
        track=user.track if user else profile.get("track"),
        state=profile.get("state"),
        first_name=profile.get("firstName"),
        last_name=profile.get("lastName"),
        image=profile.get("image"),
        has_password=bool(user and user.password_hash),
        issued_at=claims.get("iat"),
        email_verified=user.email_verified if user else None,
    )
