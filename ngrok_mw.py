from starlette.middleware.base import BaseHTTPMiddleware
class NgrokHeader(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        resp = await call_next(request)
        resp.headers["ngrok-skip-browser-warning"] = "true"
        return resp
