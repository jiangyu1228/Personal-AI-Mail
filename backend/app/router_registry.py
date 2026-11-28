from fastapi import FastAPI

from app.accounts.router import router as accounts_router
from app.ai.router import router as ai_router
from app.approvals.router import router as approvals_router
from app.auth.router import router as auth_router
from app.events.router import router as events_router
from app.mail.router import router as mail_router
from app.sync.router import router as sync_router


def register_routers(app: FastAPI) -> None:
    """集中挂载各业务领域路由，保持 main.py 精简。"""
    app.include_router(auth_router)
    app.include_router(accounts_router)
    app.include_router(sync_router)
    app.include_router(events_router)
    app.include_router(mail_router)
    app.include_router(ai_router)
    app.include_router(approvals_router)
