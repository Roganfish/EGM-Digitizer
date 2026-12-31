"""Version 1 of the public API."""

from fastapi import APIRouter

from . import exports, health, jobs, results

router = APIRouter()
for module in (health, jobs, results, exports):
    router.include_router(module.router)
