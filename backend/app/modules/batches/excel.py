"""Шаблон Excel для «Несколько отправлений» и его разбор.

Разбор только переводит ячейки в значения и отмечает ошибки формата по
ячейкам (коды: required / number / integer / tax_id / phone). Полную проверку
(город из списка, совпадение с расчётом и т.д.) делают таблица на фронте и
создание пакета — правила в одном месте, а не в двух.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.modules.batches.schemas import MAX_BATCH_ROWS

# (ключ, заголовок, обязательный, тип). Порядок колонок = порядок в шаблоне.
COLUMNS: list[tuple[str, str, bool, str]] = [
    ("recipient_full_name", "ФИО получателя / Алушы аты-жөні", True, "text"),
    ("recipient_phone", "Телефон", True, "phone"),
    ("recipient_tax_id", "ИИН/БИН / ЖСН/БСН", True, "tax_id"),
    ("recipient_company", "Компания / Компания", False, "text"),
    ("recipient_email", "Email", False, "text"),
    ("recipient_city", "Город / Қала", True, "text"),
    ("recipient_address", "Адрес / Мекенжай", True, "text"),
    ("recipient_comment", "Комментарий / Түсініктеме", False, "text"),
    ("description", "Описание груза / Жүк сипаттамасы", True, "text"),
    ("quantity", "Кол-во мест / Орын саны", True, "integer"),
    ("weight_kg", "Вес, кг / Салмағы, кг", True, "number"),
    ("width_cm", "Ширина, см / Ені, см", False, "number"),
    ("height_cm", "Высота, см / Биіктігі, см", False, "number"),
    ("depth_cm", "Длина, см / Ұзындығы, см", False, "number"),
    ("declared_value", "Объявленная ценность, ₸ / Жарияланған құны, ₸", False, "number"),
]

_EXAMPLE = [
    "Ержан Сериков", "+77011234567", "900101300123", "", "", "Астана", "ул. Кенесары, 40, кв. 12",
    "Позвонить за час", "Документы", 1, 0.5, 30, 20, 2, "",
]

MAX_FILE_BYTES = 1024 * 1024


class ExcelFormatError(ValueError):
    """Файл не похож на наш шаблон."""


def build_template() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Отправления"
    header_font = Font(bold=True, color="0B2545")
    fill = PatternFill("solid", fgColor="F1F5F9")
    required_fill = PatternFill("solid", fgColor="E6F7FA")
    for col, (_, title, required, kind) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col, value=title + (" *" if required else ""))
        cell.font = header_font
        cell.fill = required_fill if required else fill
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(col)].width = 22
        # Телефон и ИИН — текст, иначе Excel съест ведущие нули и «+».
        if kind in ("phone", "tax_id"):
            for row in range(2, MAX_BATCH_ROWS + 2):
                ws.cell(row=row, column=col).number_format = "@"
    for col, value in enumerate(_EXAMPLE, start=1):
        ws.cell(row=2, column=col, value=value)
    ws.row_dimensions[1].height = 36
    ws.freeze_panes = "A2"

    info = wb.create_sheet("Инструкция")
    lines = [
        "Одна строка — одно отправление. Строку 2 (пример) замените своими данными.",
        f"Не больше {MAX_BATCH_ROWS} строк за раз.",
        "Колонки со звёздочкой * обязательны.",
        "Город — как в списке городов на сайте (например: Алматы, Астана, Шымкент).",
        "ИИН/БИН — 12 цифр. Телефон — например +77011234567.",
        "Для посылки укажите ширину, высоту и длину в см; для документов можно не указывать.",
        "Бір жол — бір жөнелтілім. 2-жолды (үлгі) өз деректеріңізбен ауыстырыңыз.",
        "Жұлдызшасы * бар бағандар міндетті. ЖСН/БСН — 12 цифр.",
    ]
    for i, text in enumerate(lines, start=1):
        info.cell(row=i, column=1, value=text)
    info.column_dimensions["A"].width = 100

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _cell(kind: str, raw) -> tuple[object, str | None]:
    """(значение, код ошибки или None) для непустой ячейки."""
    text = _text(raw)
    if kind in ("number", "integer"):
        try:
            num = Decimal(text.replace(",", ".").replace(" ", ""))
        except InvalidOperation:
            return text, kind
        if num <= 0:
            return text, kind
        if kind == "integer":
            if num != num.to_integral_value():
                return text, "integer"
            return int(num), None
        return float(num), None
    if kind == "tax_id":
        digits = text.replace(" ", "")
        return digits, None if (len(digits) == 12 and digits.isdigit()) else "tax_id"
    if kind == "phone":
        return text, None if sum(c.isdigit() for c in text) >= 10 else "phone"
    return text, None


def parse(content: bytes) -> list[dict]:
    """Строки шаблона → [{"fields": {...}, "errors": {ключ: код}}]. Пустые строки пропускаются."""
    try:
        wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelFormatError("Не удалось прочитать файл. Загрузите .xlsx по нашему шаблону.") from exc
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if not header or "ФИО" not in _text(header[0] if header else ""):
        raise ExcelFormatError("Это не наш шаблон: скачайте шаблон и заполните его.")

    out: list[dict] = []
    for raw in rows:
        values = list(raw[: len(COLUMNS)]) + [None] * max(0, len(COLUMNS) - len(raw))
        if all(_text(v) == "" for v in values):
            continue
        if len(out) >= MAX_BATCH_ROWS:
            raise ExcelFormatError(f"В файле больше {MAX_BATCH_ROWS} строк — разделите его на несколько.")
        fields: dict[str, object] = {}
        errors: dict[str, str] = {}
        for (key, _, required, kind), value in zip(COLUMNS, values, strict=True):
            if _text(value) == "":
                fields[key] = ""
                if required:
                    errors[key] = "required"
                continue
            fields[key], err = _cell(kind, value)
            if err:
                errors[key] = err
        out.append({"fields": fields, "errors": errors})
    wb.close()
    return out
