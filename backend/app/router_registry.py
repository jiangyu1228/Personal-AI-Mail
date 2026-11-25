from fastapi import FastAPI

from app.auth.router import router as auth_router


def register_routers(app: FastAPI) -> None:
    """集中挂载各业务领域路由，保持 main.py 精简。"""
    app.include_router(auth_router)
