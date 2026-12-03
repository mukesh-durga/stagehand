"""Authentication endpoints: signup, signin, refresh, sign-out, sessions.

The access token is returned in the body (the web app keeps it in memory). The
refresh token is only ever an HttpOnly cookie scoped to ``/auth``, so page
scripts cannot read it. The cookie-authenticated endpoints (refresh, and
logout without an access token) require the CSRF token from the sign-in
response in ``X-CSRF-Token``, and an allowed Origin when the browser sends one.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import get_settings
from app.core.hardening import auth_rate_limit, client_ip, refresh_rate_limit
from app.db.models.user import User
from app.db.postgres import get_db
from app.schemas.auth import SessionRead, TokenResponse, UserCreate, UserLogin, UserRead
from app.services import auth_service
from app.services.exceptions import (
    CsrfError,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidTokenError,
    RefreshInProgressError,
)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "stagehand_refresh"


def _client(request: Request) -> auth_service.ClientInfo:
    return auth_service.ClientInfo(user_agent=request.headers.get("user-agent"), ip=client_ip(request))


def _set_refresh_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        REFRESH_COOKIE, token, max_age=settings.session_days * 86400, path=settings.cookie_path,
        httponly=True, secure=settings.secure_cookies, samesite=settings.cookie_samesite,
    )


def _clear_refresh_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(REFRESH_COOKIE, path=settings.cookie_path, httponly=True,
                           secure=settings.secure_cookies, samesite=settings.cookie_samesite)


def _check_origin(request: Request) -> None:
    """Cookie-authenticated requests from a page on another origin are refused.
    (Browsers send Origin on cross-origin POSTs; non-browser clients may omit it.)"""
    origin = request.headers.get("origin")
    if origin is not None and origin not in get_settings().cors_origins:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Origin not allowed")


def _respond(response: Response, issued: auth_service.IssuedTokens) -> TokenResponse:
    _set_refresh_cookie(response, issued.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    return issued.response


@router.post("/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(auth_rate_limit)])
def signup(payload: UserCreate, request: Request, response: Response,
           db: Session = Depends(get_db)) -> TokenResponse:
    try:
        return _respond(response, auth_service.signup(db, payload, _client(request)))
    except auth_service.SignupNotAllowedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    except EmailAlreadyExistsError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="An account with this email already exists")


@router.post("/signin", response_model=TokenResponse, dependencies=[Depends(auth_rate_limit)])
def signin(payload: UserLogin, request: Request, response: Response,
           db: Session = Depends(get_db)) -> TokenResponse:
    try:
        return _respond(response, auth_service.signin(db, payload, _client(request)))
    except InvalidCredentialsError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(refresh_rate_limit)])
def refresh(request: Request, response: Response, db: Session = Depends(get_db)) -> TokenResponse | JSONResponse:
    _check_origin(request)
    try:
        issued = auth_service.refresh(db, request.cookies.get(REFRESH_COOKIE),
                                      request.headers.get("x-csrf-token"))
    except CsrfError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except RefreshInProgressError:
        # Another tab rotated this token a moment ago; its response set the new
        # cookie, so the client retries once and succeeds.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail={"error": "refresh_in_progress", "message": "Retry the refresh."})
    except InvalidTokenError as exc:
        failed = JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(exc)})
        _clear_refresh_cookie(failed)
        return failed
    return _respond(response, issued)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> Response:
    """Revoke the current session: via the access token when it is still valid,
    otherwise via the refresh cookie (+ CSRF token)."""
    auth = request.headers.get("authorization", "")
    done = False
    if auth.lower().startswith("bearer "):
        try:
            token = auth[7:].strip()
            user = auth_service.get_user_from_token(db, token)
            done = auth_service.revoke_session(db, user, uuid.UUID(auth_service.decode(token)["sid"]))
        except InvalidTokenError:
            done = False
    if not done:
        _check_origin(request)
        try:
            auth_service.logout_with_refresh(db, request.cookies.get(REFRESH_COOKIE),
                                             request.headers.get("x-csrf-token"))
        except CsrfError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    response.status_code = status.HTTP_204_NO_CONTENT
    _clear_refresh_cookie(response)
    return response


@router.post("/logout-all", status_code=status.HTTP_200_OK)
def logout_all(response: Response, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)) -> dict[str, int]:
    revoked = auth_service.revoke_all(db, user)
    _clear_refresh_cookie(response)
    return {"revoked_sessions": revoked}


@router.get("/sessions", response_model=list[SessionRead])
def sessions(request: Request, user: User = Depends(get_current_user),
             db: Session = Depends(get_db)) -> list[SessionRead]:
    return auth_service.list_sessions(db, user, getattr(request.state, "session_id", None))


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke(session_id: uuid.UUID, user: User = Depends(get_current_user),
           db: Session = Depends(get_db)) -> Response:
    if not auth_service.revoke_session(db, user, session_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserRead)
def me(current_user: User = Depends(get_current_user)) -> UserRead:
    return auth_service.current_user_read(current_user)
