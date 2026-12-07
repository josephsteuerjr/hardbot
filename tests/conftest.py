"""
Общая настройка тестов: пути к server/ и engine/, UTF-8 вывод (консоль бывает cp1251),
изолированная временная БД (рабочую hardbot.db не трогаем), синтетический ADMIN_ID.

Смысл файла — чтобы «одна команда pytest» была правдой. Всё, что раньше требовалось
сделать руками до запуска, делается здесь: инструкция человеку, которую человек не
прочитает, — это не настройка, а мина.
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# ВЛАДЕЛЕЦ ДЛЯ ТЕСТОВ. server/config.py читает ADMIN_ID из окружения ОДИН раз при
# импорте, и без него ADMIN_ID=0. Ноль — не «владельца нет», а «владелец с id 0»:
# проверки вида uid == ADMIN_ID не совпадают ни с кем, и тесты роли владельца
# получают 403 «not a manager». Раньше это лечили строкой ADMIN_ID=… в окружении
# перед запуском (то есть не лечили). Ставим синтетический id здесь, ДО импорта
# server-модулей; настоящее окружение, если оно задано, главнее.
os.environ.setdefault("ADMIN_ID", "700700700")

sys.path.insert(0, str(ROOT / "server"))
# Pure helpers of the analyst kit must also work when a module is run alone.
sys.path.insert(0, str(ROOT / "pult"))
# engine/ (аналитический движок) в пакет для ИТ не входит — его тесты пропускаются
# сами (см. needs_engine в tests/test_security.py: проверяется и каталог, и fastapi).
if (ROOT / "engine").is_dir():
    sys.path.insert(0, str(ROOT / "engine"))

# Вывод кириллицы/эмодзи при фейлах на cp1251-консоли — не падать в UnicodeEncodeError.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

# Тесты, трогающие БД, работают в отдельной временной папке (НЕ рабочая БД).
os.environ.setdefault("APP_DATA", tempfile.mkdtemp(prefix="hard_pytest_"))


@pytest.fixture(autouse=True)
def _engine_stays_first():
    """Тесты пульта вставляют `pult/` в начало sys.path, а там лежит `pult/app.py` —
    впереди всех он затенял бы пакет движка `app` (engine/app), и `import app.main`
    в тестах движка получал бы сборку пульта. Держим engine/ первым, как и задумано
    выше: остальным папкам достаточно просто быть в пути."""
    engine = str(ROOT / "engine")
    if sys.path[:1] != [engine]:
        while engine in sys.path:
            sys.path.remove(engine)
        sys.path.insert(0, engine)
    yield


@pytest.fixture(autouse=True)
def _admin_access_starts_fresh():
    """Каждый тест начинает с сервера, где ещё не привязано ни одного устройства.

    Мастер-ключ открывает данные только до самой ПЕРВОЙ привязки, и флаг об этом
    односторонний — иначе обладатель ключа отзывал бы все устройства и возвращал
    себе полный доступ. База у прогона одна на всех, поэтому без сброса первый же
    тест, привязавший устройство, отбирал бы ключ у всех следующих: падения
    выглядели бы как поломка доступа, а на деле это соседний тест.
    """
    try:
        import db
    except ImportError:
        yield
        return
    # Отметка живёт и файлом рядом с базой (переживает подмену базы), поэтому
    # сбрасываем обе: иначе первая же привязка разжаловала бы ключ навсегда.
    marker = getattr(db, "admin_bootstrap_marker", None)
    if marker is not None:
        try:
            marker().unlink(missing_ok=True)
        except OSError:
            pass
    try:
        with db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key=?", (db.ADMIN_BOOTSTRAP_KEY,))
            conn.execute("DELETE FROM admin_devices")
            conn.execute("DELETE FROM admin_enroll_codes")
            conn.commit()
    except Exception:  # noqa: BLE001 — таблиц может ещё не быть: тест их и создаёт
        pass
    try:
        import web
        web._ADMIN_FAILS.clear()
        web._ADMIN_DEVICE_FAILS.clear()
        web._ADMIN_GATE_FAILS.clear()
        web._ADMIN_GATE_DEVICE_FAILS.clear()
        web._ADMIN_REGISTER_FAILS.clear()
        web._ADMIN_REGISTER_DEVICE_FAILS.clear()
    except (ImportError, AttributeError):
        pass
    yield


@pytest.fixture(autouse=True)
def _pult_settings_stay_untouched():
    """Рабочие настройки пульта не должны переживать тесты.

    `Settings(...)` без явного пути указывает на боевой
    `pult/настройки пульта.json`, а окно пульта сохраняет настройки при закрытии.
    10.09.2026 тест, забывший про tmp_path, затёр владельцу адрес сервера, токен
    устройства и путь к папкам портфелей — пульт перестал ходить на сервер, и
    выяснилось это только через полчаса. Сторож возвращает файл на место и сразу
    называет виноватый тест.
    """
    path = ROOT / "pult" / "настройки пульта.json"
    before = path.read_bytes() if path.is_file() else None
    yield
    after = path.read_bytes() if path.is_file() else None
    if after == before:
        return
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(before)
    raise AssertionError(
        "тест изменил pult/настройки пульта.json — передавай путь явно: "
        "Settings({...}, tmp_path / 'настройки пульта.json')")
