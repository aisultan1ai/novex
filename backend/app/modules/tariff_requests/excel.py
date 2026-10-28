"""Тарифная сетка ↔ Excel: перевозчик скачивает текущую сетку, правит, загружает.

Разбор только читает ячейки; проверку сетки (диапазоны, пересечения) делает
validate_grid при подаче заявки — правила в одном месте.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from app.modules.tariff_requests.service import MAX_GRID_ROWS

COLUMNS: list[tuple[str, str, str]] = [
    ("zone", "Зона / Аймақ", "int"),
    ("weight_from_kg", "Вес от, кг / Салмағы бастап, кг", "num"),
    ("weight_to_kg", "Вес до, кг / Салмағы дейін, кг", "num"),
    ("base_price", "Цена, ₸ / Баға, ₸", "num"),
    ("per_unit_price", "Доплата за шаг, ₸ / Қадамға қосымша, ₸", "num"),
    ("per_unit_weight_kg", "Шаг, кг / Қадам, кг", "num"),
    ("eta_days_min", "Срок от, дн. / Мерзім бастап, күн", "int"),
    ("eta_days_max", "Срок до, дн. / Мерзім дейін, күн", "int"),
]

MAX_FILE_BYTES = 1024 * 1024


class GridExcelError(ValueError):
    pass


def build(rows: list[dict]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Тарифы"
    for col, (_, title, _) in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=col, value=title)
        c.font = Font(bold=True, color="0B2545")
        c.fill = PatternFill("solid", fgColor="F1F5F9")
        ws.column_dimensions[get_column_letter(col)].width = 24
    for r, row in enumerate(rows, start=2):
        for col, (key, _, kind) in enumerate(COLUMNS, start=1):
            v = row.get(key)
            if v is not None and kind == "num":
                v = float(v)
            ws.cell(row=r, column=col, value=v)
    ws.freeze_panes = "A2"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse(content: bytes) -> list[dict]:
    """Строки файла → список словарей сетки. Ошибка формата → GridExcelError."""
    try:
        wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise GridExcelError("Не удалось прочитать файл. Загрузите .xlsx, скачанный со страницы тарифов.") from exc
    rows_iter = wb.worksheets[0].iter_rows(values_only=True)
    header = next(rows_iter, None)
    if not header or "Зона" not in str(header[0] or ""):
        raise GridExcelError("Это не файл тарифной сетки: скачайте текущую сетку и правьте её.")
    out: list[dict] = []
    for line, raw in enumerate(rows_iter, start=2):
        values = list(raw[: len(COLUMNS)]) + [None] * max(0, len(COLUMNS) - len(raw))
        if all(v is None or str(v).strip() == "" for v in values):
            continue
        if len(out) >= MAX_GRID_ROWS:
            raise GridExcelError(f"Слишком много строк в сетке (максимум {MAX_GRID_ROWS}).")
        row: dict = {}
        for (key, _, kind), v in zip(COLUMNS, values, strict=True):
            if v is None or str(v).strip() == "":
                row[key] = None
                continue
            try:
                num = Decimal(str(v).replace(",", ".").replace(" ", ""))
            except InvalidOperation as exc:
                raise GridExcelError(f"Строка {line}: в колонке «{_short(key)}» должно быть число.") from exc
            row[key] = int(num) if kind == "int" else format(num.normalize(), "f")
        out.append(row)
    wb.close()
    return out


def _short(key: str) -> str:
    return next(title for k, title, _ in COLUMNS if k == key).split(" / ")[0]
