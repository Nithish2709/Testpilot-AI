"""Authentication and RBAC endpoints."""

from typing import Optional
import uuid
from fastapi import APIRouter, Depends, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from app.api.deps import bearer_scheme, enforce_rate_limit, get_current_user, get_db_session, require_roles
from app.models import User
from app.schemas.auth import LoginRequest, LogoutRequest, RefreshTokenRequest, RegisterRequest, RoleUpdateRequest, TokenPairOut, UserOut
from app.schemas.common import ApiResponse
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"], dependencies=[Depends(enforce_rate_limit)])


@router.post(
    "/register",
    response_model=ApiResponse[UserOut],
    status_code=status.HTTP_201_CREATED,
    summary="Register a new developer account",
)
def register(payload: RegisterRequest, db: Session = Depends(get_db_session)):
    user = AuthService.register(db, username=payload.username, email=payload.email, password=payload.password)
    return ApiResponse(message="User registered successfully", data=user)


@router.post(
    "/login",
    response_model=ApiResponse[TokenPairOut],
    status_code=status.HTTP_200_OK,
    summary="Authenticate with email and password to receive JWT access & refresh tokens",
)
def login(payload: LoginRequest, db: Session = Depends(get_db_session)):
    tokens = AuthService.login(db, email=payload.email, password=payload.password)
    return ApiResponse(message="Login successful", data=tokens)


@router.post(
    "/refresh",
    response_model=ApiResponse[TokenPairOut],
    status_code=status.HTTP_200_OK,
    summary="Rotate refresh token and issue a new JWT token pair",
)
def refresh_token(payload: RefreshTokenRequest, db: Session = Depends(get_db_session)):
    tokens = AuthService.refresh(db, refresh_token=payload.refresh_token)
    return ApiResponse(message="Token refreshed successfully", data=tokens)


@router.post(
    "/logout",
    response_model=ApiResponse[dict],
    status_code=status.HTTP_200_OK,
    summary="Revoke current access and optional refresh tokens",
)
def logout(
    payload: Optional[LogoutRequest] = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    current_user: User = Depends(get_current_user),
):
    token_str = credentials.credentials if credentials else ""
    AuthService.logout(
        access_token=token_str,
        refresh_token=payload.refresh_token if payload else None,
        actor_id=str(current_user.user_id),
    )
    return ApiResponse(message="Logged out successfully", data={"revoked": True})


@router.get(
    "/me",
    response_model=ApiResponse[UserOut],
    status_code=status.HTTP_200_OK,
    summary="Get authenticated user profile",
)
def get_me(current_user: User = Depends(get_current_user)):
    return ApiResponse(message="Current user retrieved", data=UserOut.model_validate(current_user))


@router.patch(
    "/users/{user_id}/role",
    response_model=ApiResponse[UserOut],
    status_code=status.HTTP_200_OK,
    summary="Update a user's RBAC role (Admin only)",
)
def update_role(
    user_id: uuid.UUID,
    payload: RoleUpdateRequest,
    db: Session = Depends(get_db_session),
    admin_user: User = Depends(require_roles("admin")),
):
    updated = AuthService.update_user_role(db, user_id, payload.role, actor_id=str(admin_user.user_id))
    return ApiResponse(message="User role updated successfully", data=updated)
