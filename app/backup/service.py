# app/backup/service.py
# ============================================================
# Экспорт и импорт ВСЕХ данных приложения одним JSON-файлом.
#
# Зачем: переносить базу между окружениями (Railway Postgres <->
# локальный SQLite на ПК <-> другой проект Railway) без pg_dump и
# без компьютера — кнопкой из браузера, в том числе с телефона.
#
# Принципы:
# - Список таблиц берётся из SQLModel.metadata, а не перечисляется
#   вручную: новая таблица в моделях автоматически попадает в
#   экспорт/импорт без правок этого файла.
# - Порядок вставки — metadata.sorted_tables (родители раньше
#   детей, учитывает внешние ключи); удаление — в обратном порядке.
# - Типы значений приводятся по типу колонки (date/datetime/bool/
#   float/int) — поэтому файл одинаково читается и SQLite, и
#   PostgreSQL (булевы и даты в SQLite хранятся иначе).
# - После импорта в PostgreSQL счётчики id (sequences) выставляются
#   на max(id) — иначе первая же новая запись получит занятый id.
# - Колонки, которых нет в текущей модели (например, из бэкапа
#   старой версии), пропускаются и попадают в отчёт; колонки,
#   которых нет в файле, получают значение по умолчанию.
# ============================================================

import datetime as dt
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Float, Integer, Numeric, Time, text
from sqlmodel import Session, SQLModel

# Модели регистрируют таблицы в SQLModel.metadata при импорте.
# tables.py тянет за собой все модели движка; DocumentCounter не
# входит в ALL_TABLES (читается только через document_numbering),
# но тоже обязана попасть в бэкап — импортируем явно.
import app.engine.tables  # noqa: F401
import app.models.document_counter  # noqa: F401

BACKUP_FORMAT = "calc_el_panel_backup"
BACKUP_FORMAT_VERSION = 1

_INSERT_CHUNK = 500


class BackupError(Exception):
    """Ошибка бэкапа с понятным пользователю текстом (HTTP 4xx)."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _tables():
    # sorted_tables: родительские таблицы раньше дочерних.
    return list(SQLModel.metadata.sorted_tables)


def _to_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _from_json_value(column, value: Any) -> Any:
    """Приводит значение из JSON к Python-типу колонки."""
    if value is None:
        return None
    col_type = column.type
    try:
        # DateTime проверяем РАНЬШЕ Date: в SQLAlchemy они разные классы,
        # но строка даты и строка даты-времени различаются по формату.
        if isinstance(col_type, DateTime):
            return dt.datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(col_type, Time):
            # document_time (calculation и др.): SQLite принимает только
            # объект time, строка из JSON не годится.
            return dt.time.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(col_type, Date):
            if isinstance(value, str):
                return dt.date.fromisoformat(value[:10])
            return value
        if isinstance(col_type, Boolean):
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "t", "yes")
            return bool(value)
        if isinstance(col_type, Integer):
            return int(value)
        if isinstance(col_type, (Float, Numeric)):
            return float(value)
    except (ValueError, TypeError) as err:
        raise BackupError(
            f"Не удалось прочитать значение {value!r} для колонки "
            f"{column.table.name}.{column.name}: {err}"
        )
    return value


def export_data(session: Session, app_version: str) -> dict:
    """Собирает все таблицы в один словарь, готовый к json.dumps."""
    result: dict[str, list[dict]] = {}
    for table in _tables():
        rows = session.execute(table.select().order_by(*table.primary_key.columns)).mappings().all()
        result[table.name] = [
            {key: _to_json_value(val) for key, val in row.items()} for row in rows
        ]
    return {
        "format": BACKUP_FORMAT,
        "format_version": BACKUP_FORMAT_VERSION,
        "app_version": app_version,
        "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "row_counts": {name: len(rows) for name, rows in result.items()},
        "tables": result,
    }


def _count_rows(session: Session) -> int:
    total = 0
    for table in _tables():
        total += session.execute(text(f'SELECT COUNT(*) FROM "{table.name}"')).scalar() or 0
    return total


def _reset_postgres_sequences(session: Session) -> None:
    """После вставки строк с явными id сдвигает sequence каждой
    таблицы на max(id), чтобы новые записи не получали занятые id.
    Только PostgreSQL — в SQLite id продолжается от max(rowid) сам."""
    if session.get_bind().dialect.name != "postgresql":
        return
    for table in _tables():
        if "id" not in table.c or not table.c.id.primary_key:
            continue
        session.execute(text(
            f"SELECT setval(pg_get_serial_sequence('\"{table.name}\"', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM \"{table.name}\"), 1), "
            f"(SELECT MAX(id) IS NOT NULL FROM \"{table.name}\"))"
        ))


def import_data(session: Session, payload: dict, replace: bool) -> dict:
    """Загружает данные из словаря export_data().

    replace=False — импорт только в ПУСТУЮ базу (все таблицы без
    строк); иначе BackupError 409. replace=True — сначала удаляет
    ВСЕ строки всех таблиц, потом вставляет данные из файла.
    Всё выполняется в одной транзакции: при любой ошибке база
    остаётся как была (откат).
    """
    if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
        raise BackupError("Это не файл экспорта ЭлектроЩит (нет метки формата).")
    if payload.get("format_version") != BACKUP_FORMAT_VERSION:
        raise BackupError(
            f"Неподдерживаемая версия формата: {payload.get('format_version')!r}."
        )
    data = payload.get("tables")
    if not isinstance(data, dict):
        raise BackupError("В файле нет раздела tables.")

    tables = _tables()
    known = {t.name for t in tables}
    unknown_tables = sorted(set(data) - known)

    try:
        existing = _count_rows(session)
        if existing and not replace:
            raise BackupError(
                f"В базе уже есть данные ({existing} строк). Импорт без замены "
                "возможен только в пустую базу.",
                status_code=409,
            )

        if replace:
            for table in reversed(tables):  # дети раньше родителей
                session.execute(table.delete())

        inserted: dict[str, int] = {}
        skipped_columns: dict[str, list[str]] = {}
        for table in tables:
            rows = data.get(table.name) or []
            if not rows:
                continue
            prepared = []
            for raw in rows:
                if not isinstance(raw, dict):
                    raise BackupError(f"Таблица {table.name}: строка не является объектом.")
                row = {}
                for key, value in raw.items():
                    if key in table.c:
                        row[key] = _from_json_value(table.c[key], value)
                    else:
                        skipped_columns.setdefault(table.name, [])
                        if key not in skipped_columns[table.name]:
                            skipped_columns[table.name].append(key)
                prepared.append(row)
            # executemany берёт набор ключей из первой строки пачки, поэтому
            # строки с разным набором колонок (файл от другой версии
            # приложения) вставляем отдельными группами. Недостающие в
            # файле колонки НЕ подставляем как NULL — пусть сработает
            # значение по умолчанию на стороне БД; если его нет и колонка
            # NOT NULL, вся транзакция откатится с понятной причиной.
            groups: dict[tuple, list[dict]] = {}
            for row in prepared:
                groups.setdefault(tuple(sorted(row)), []).append(row)
            for group_rows in groups.values():
                for i in range(0, len(group_rows), _INSERT_CHUNK):
                    session.execute(table.insert(), group_rows[i:i + _INSERT_CHUNK])
            inserted[table.name] = len(prepared)

        _reset_postgres_sequences(session)
        session.commit()
    except BackupError:
        session.rollback()
        raise
    except Exception as err:  # noqa: BLE001 — откатываем и отдаём текст человеку
        session.rollback()
        raise BackupError(f"Импорт отменён, база не изменена. Причина: {err}", status_code=500)

    return {
        "inserted": inserted,
        "total": sum(inserted.values()),
        "unknown_tables": unknown_tables,
        "skipped_columns": skipped_columns,
    }
