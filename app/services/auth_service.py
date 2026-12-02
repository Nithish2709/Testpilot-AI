"""Authentication service using Argon2id password hashing and JWT + Redis token revocation."""

import uuid
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, ConflictError, NotFoundError
from app.core.middleware import log_audit_event
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    revoke_token,
    verify_password,
)
from app.models import User
from app.repositories.domain import UserRepository
from app.schemas.auth import TokenPairOut, UserOut


class AuthService:
    @staticmethod
    def register(db: Session, username: str, email: str, password: str) -> UserOut:
        existing = UserRepository.get_by_email(db, email)
        if existing:
            raise ConflictError(code="EMAIL_ALREADY_REGISTERED", message="A user with this email already exists.")

        pw_hash = hash_password(password)
        # Never trust client-supplied role during self-registration; default strictly to 'developer'
        user = UserRepository.create(db, username=username, email=email, password_hash=pw_hash, role="developer")
        db.commit()
        log_audit_event("AUTH_REGISTER", actor_id=str(user.user_id), resource_type="user", resource_id=str(user.user_id))
        return UserOut.model_validate(user)

    @staticmethod
    def login(db: Session, email: str, password: str) -> TokenPairOut:
        user = UserRepository.get_by_email(db, email)
        if not user or not verify_password(password, user.password_hash):
            log_audit_event("AUTH_LOGIN_FAILED", outcome="failure", metadata={"email": email.lower()})
            raise AuthenticationError(code="INVALID_CREDENTIALS", message="Invalid email or password.")

        settings = get_settings()
        access_token = create_access_token(str(user.user_id), user.role)
        refresh_token = create_refresh_token(str(user.user_id), user.role)
        log_audit_event("AUTH_LOGIN", actor_id=str(user.user_id), resource_type="user", resource_id=str(user.user_id))
        return TokenPairOut(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=settings.access_token_expire_minutes * 60,
            user=UserOut.model_validate(user),
        )

    @staticmethod
    def refresh(db: Session, refresh_token: str) -> TokenPairOut:
        payload = decode_token(refresh_token, expected_type="refresh")
        user_id = uuid.UUID(payload["sub"])
        user = UserRepository.get_by_id(db, user_id)
        if not user:
            raise AuthenticationError(code="USER_NOT_FOUND", message="Authenticated user no longer exists.")

        # Rotate refresh token
        revoke_token(refresh_token)
        settings = get_settings()
        new_access = create_access_token(str(user.user_id), user.role)
        new_refresh = create_refresh_token(str(user.user_id), user.role)
        return TokenPairOut(
            access_token=new_access,
            refresh_token=new_refresh,
            expires_in=settings.access_token_expire_minutes * 60,
            user=UserOut.model_validate(user),
        )

    @staticmethod
    def logout(access_token: str, refresh_token: str | None = None, actor_id: str | None = None) -> None:
        revoke_token(access_token)
        if refresh_token:
            revoke_token(refresh_token)
        log_audit_event("AUTH_LOGOUT", actor_id=actor_id, resource_type="session")

    @staticmethod
    def update_user_role(db: Session, target_user_id: uuid.UUID, new_role: str, actor_id: str) -> UserOut:
        user: User | None = UserRepository.get_by_id(db, target_user_id)
        if not user:
            raise NotFoundError(code="USER_NOT_FOUND", message="The requested user does not exist.")
        user.role = new_role
        db.commit()
        db.refresh(user)
        log_audit_event(
            "ADMIN_ROLE_UPDATE",
            actor_id=actor_id,
            resource_type="user",
            resource_id=str(target_user_id),
            metadata={"new_role": new_role},
        )
        return UserOut.model_validate(user)
