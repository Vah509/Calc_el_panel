# app/backup/router.py
# ============================================================
# Страница /backup и API экспорта/импорта данных.
#   POST /api/backup/export  -> скачивает JSON-файл со всеми данными
#   POST /api/backup/import  -> загружает JSON (multipart: file,
#                               replace, confirm)
#
# В приложении НЕТ авторизации вообще (на момент v110), а импорт с
# заменой стирает всю базу. Поэтому два предохранителя:
# 1. Опциональный ключ: если на сервере задана переменная окружения
#    BACKUP_TOKEN, оба действия требуют этот ключ (заголовок
#    X-Backup-Token). Не задана — работает без ключа (как всё
#    остальное приложение).
# 2. Импорт с заменой требует вписать слово ЗАМЕНИТЬ (confirm).
# Оба действия — POST, чтобы их нельзя было вызвать простой ссылкой.
# ============================================================

import hmac
import json
import os
from datetime import datetime

from fastapi import APIRouter, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from app.backup.page import render_backup_page
from app.backup.service import BackupError, export_data, import_data
from app.database import get_session
from app.version import APP_VERSION

REPLACE_CONFIRM_WORD = "ЗАМЕНИТЬ"
MAX_IMPORT_BYTES = 50 * 1024 * 1024  # 50 МБ — с большим запасом для JSON одной фирмы


def _check_token(provided: str | None) -> None:
    expected = os.environ.get("BACKUP_TOKEN", "")
    if not expected:
        return
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Неверный ключ (BACKUP_TOKEN).")


def register_backup(app: FastAPI, templates: Jinja2Templates) -> None:
    router = APIRouter(tags=["backup"])

    @router.get("/backup", response_class=HTMLResponse)
    def backup_page():
        return render_backup_page(
            templates.env,
            token_required=bool(os.environ.get("BACKUP_TOKEN", "")),
            confirm_word=REPLACE_CONFIRM_WORD,
        )

    @router.post("/api/backup/export")
    def backup_export(x_backup_token: str | None = Header(default=None)):
        _check_token(x_backup_token)
        session_gen = get_session()
        session = next(session_gen)
        try:
            payload = export_data(session, APP_VERSION)
        finally:
            session_gen.close()
        body = json.dumps(payload, ensure_ascii=False, indent=1)
        filename = f"elektroshchit_{APP_VERSION}_{datetime.now():%Y-%m-%d_%H%M}.json"
        return Response(
            content=body.encode("utf-8"),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Backup-Rows": str(sum(payload["row_counts"].values())),
            },
        )

    @router.post("/api/backup/import")
    async def backup_import(
        file: UploadFile = File(...),
        replace: bool = Form(False),
        confirm: str = Form(""),
        x_backup_token: str | None = Header(default=None),
    ):
        _check_token(x_backup_token)
        if replace and confirm.strip() != REPLACE_CONFIRM_WORD:
            raise HTTPException(
                status_code=422,
                detail=f"Для замены всех данных впишите слово {REPLACE_CONFIRM_WORD}.",
            )
        raw = await file.read(MAX_IMPORT_BYTES + 1)
        if len(raw) > MAX_IMPORT_BYTES:
            raise HTTPException(status_code=413, detail="Файл слишком большой (больше 50 МБ).")
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise HTTPException(status_code=422, detail=f"Файл не читается как JSON: {err}")

        session_gen = get_session()
        session = next(session_gen)
        try:
            report = import_data(session, payload, replace=replace)
        except BackupError as err:
            raise HTTPException(status_code=err.status_code, detail=err.message)
        finally:
            session_gen.close()
        return {
            "message": f"Загружено строк: {report['total']}.",
            **report,
        }

    app.include_router(router)
