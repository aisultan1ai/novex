"""Запись в разделе перевозчиков админки сбрасывает кэш тарифных сеток, чтение — нет."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.api.v1 import admin_carriers


def _run(method: str) -> None:
    gen = admin_carriers._invalidate_tariff_grids_after_write(SimpleNamespace(method=method))
    next(gen)  # обработчик выполняется здесь
    with pytest.raises(StopIteration):
        next(gen)


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_write_invalidates(method):
    with patch.object(admin_carriers, "invalidate_tariff_grids") as inv:
        _run(method)
    inv.assert_called_once()


def test_read_does_not_invalidate():
    with patch.object(admin_carriers, "invalidate_tariff_grids") as inv:
        _run("GET")
    inv.assert_not_called()


def test_router_has_the_dependency():
    deps = [d.dependency for d in admin_carriers.router.dependencies]
    assert admin_carriers._invalidate_tariff_grids_after_write in deps
