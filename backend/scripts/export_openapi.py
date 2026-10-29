"""Выгрузка OpenAPI для мобильного приложения (Novex-mobile).

    python -m scripts.export_openapi --out ../../Novex-mobile/openapi.json            # клиентский
    python -m scripts.export_openapi --out openapi.full.json --full                  # весь API

Клиентская версия — только то, что нужно приложению клиента: без админки,
кабинета перевозчика, служебных эндпоинтов CSE и заявок партнёров. Из неё
убраны неиспользуемые схемы и cookie-параметр сайта (приложение ходит с
Bearer-токеном), добавлен заголовок языка X-Locale.

Сервер и база не нужны: схема строится из кода.

Защита от утечки: каждый эндпоинт клиентского файла проверяется по коду —
если ему нужны права админа, оператора или перевозчика (в том числе через
зависимости роутера), выгрузка падает. Новый служебный эндпоинт под
«клиентским» путём не попадёт к подрядчику незамеченным.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys

# Префиксы и пути, которые в клиентский файл не попадают.
_EXCLUDED_PREFIXES = (
    "/api/v1/admin",
    "/api/v1/carrier/",               # кабинет перевозчика
    "/api/v1/carriers/cse/waybills",  # служебные операции CSE (админ / оператор)
    "/api/v1/carriers/cse/pickup-requests",
    "/api/v1/partners",
)
_EXCLUDED_OPERATIONS = {
    ("/", "get"),
    ("/api/v1/orders/{draft_id}/tracking", "post"),  # добавить событие — только админ
}

_LOCALE_HEADER = {
    "name": "X-Locale",
    "in": "header",
    "required": False,
    "description": "Язык ответа: ru или kk. Тексты ошибок (`detail`) и уведомлений приходят на этом языке.",
    "schema": {"type": "string", "enum": ["ru", "kk"], "default": "ru"},
}

_METHODS = ("get", "post", "put", "patch", "delete")

# Зависимости, по которым эндпоинт считается служебным (не для клиента).
_STAFF_GUARDS = {"require_admin", "require_admin_or_operator", "require_carrier", "get_current_carrier_id"}


def _guards(dependant) -> set[str]:
    names = set()
    for dep in dependant.dependencies:
        if dep.call is not None:
            names.add(getattr(dep.call, "__name__", ""))
        names |= _guards(dep)
    return names


def staff_only_operations(app, spec: dict) -> list[str]:
    """Операции файла, которым нужны права сотрудника или перевозчика."""
    from fastapi.routing import APIRoute

    leaks = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path not in spec["paths"]:
            continue
        if not _guards(route.dependant) & _STAFF_GUARDS:
            continue
        for method in route.methods:
            if method.lower() in spec["paths"][route.path]:
                leaks.append(f"{method} {route.path}")
    return sorted(leaks)


def _client_spec(spec: dict) -> dict:
    # app.openapi() кэширует схему — фильтруем копию, не сам кэш.
    spec = copy.deepcopy(spec)
    paths: dict = {}
    for path, item in spec["paths"].items():
        if path.startswith(_EXCLUDED_PREFIXES):
            continue
        ops = {}
        for method, op in item.items():
            if method in _METHODS and (path, method) in _EXCLUDED_OPERATIONS:
                continue
            if method in _METHODS:
                params = [p for p in op.get("parameters", []) if not (p.get("in") == "cookie")]
                op["parameters"] = params + [_LOCALE_HEADER]
            ops[method] = op
        if any(m in ops for m in _METHODS):
            paths[path] = ops
    spec["paths"] = paths

    # Оставить только схемы, на которые есть ссылки (с учётом вложенных).
    schemas = spec.get("components", {}).get("schemas", {})
    used: set[str] = set()
    pending = set(re.findall(r'#/components/schemas/([\w.\-]+)', json.dumps(paths)))
    while pending:
        name = pending.pop()
        if name in used or name not in schemas:
            continue
        used.add(name)
        pending |= set(re.findall(r'#/components/schemas/([\w.\-]+)', json.dumps(schemas[name])))
    spec["components"]["schemas"] = {k: v for k, v in schemas.items() if k in used}

    spec["info"]["title"] = "Novex API — клиент"
    spec["info"]["description"] = (
        "Клиентская часть API Novex для мобильного приложения. Базовый путь /api/v1. "
        "Авторизация: заголовок Authorization: Bearer <access_token> из POST /auth/login. "
        "Ошибки: {\"detail\": \"текст\"}; 422 — {\"detail\": [{\"loc\": [...], \"msg\": \"...\"}]}."
    )
    return spec


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="куда записать JSON")
    parser.add_argument("--full", action="store_true", help="весь API, без фильтра")
    args = parser.parse_args()

    # Схема не зависит от окружения; не подключаемся ни к чему и не читаем боевые настройки.
    os.environ.setdefault("ENVIRONMENT", "development")
    from app.main import app

    spec = app.openapi()
    if not args.full:
        spec = _client_spec(spec)
        leaks = staff_only_operations(app, spec)
        if leaks:
            print("Служебные эндпоинты попали в клиентский файл — добавьте их в исключения:", file=sys.stderr)
            print("\n".join(f"  {x}" for x in leaks), file=sys.stderr)
            sys.exit(1)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False, indent=2)
    print(f"{args.out}: {len(spec['paths'])} paths, {len(spec['components']['schemas'])} schemas")


if __name__ == "__main__":
    main()
