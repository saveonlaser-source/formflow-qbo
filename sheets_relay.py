from fastapi import APIRouter, Response
import httpx

router = APIRouter()
SHEETS_WEBAPP = "https://script.google.com/macros/s/AKfycbyIP4OMi3NA7xI_1jTEg6ZysWQQ7sI0cwhA_lbWMY3360t6lSazk3lctkdq-X8gAc9tcA/exec"

@router.post("/api/sheets/log")
async def sheets_log(payload: dict):
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(SHEETS_WEBAPP, json=payload)
    except Exception:
        pass
    return Response(status_code=204)
