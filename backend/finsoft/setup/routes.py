"""HTTP transport for first-time set-up: whether it is needed, and creating the books. Protected like every route: before a
user exists only this computer is served, and writes need the app's token and Origin."""

from fastapi import Body, HTTPException, Request

from ..security.auth import actor
from .answers import parse
from .service import AlreadySetUp


def install(app, service):
    @app.get("/api/v1/setup")
    def status():
        return service.status()

    @app.post("/api/v1/setup", status_code=201)
    def create(request: Request, value: dict = Body(...)):
        try:
            return service.create(parse(value), actor(request))
        except AlreadySetUp as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
