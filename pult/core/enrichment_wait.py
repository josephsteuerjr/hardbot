"""Лист ожидания занятых книг при обогащении (06.12.2026).

Занятая книга (открыта в Excel) раньше попадала в отчёт с текстом «прогони
заново, когда книгу закроют» — и на этом всё: оператор должен был сам
вспомнить о ней и прогнать снова. Теперь задание такой книги встаёт в лист
ожидания и дописывается само, как только книга освободится (или по кнопке).

Хранится отдельной таблицей в журнале задач пульта (``jobs.sqlite3``), поэтому
переживает перезапуск программы. Ожидание несёт ровно то, что нужно для
записи: строки, окно дат, решения оператора и карту полей той же выгрузки.

Намеренные ограничения:
* ожидание живёт 14 дней, потом закрывается с исходом «не записано» — строки
  за это время уезжают в других прогонах, и повтор старым слепком откатывал
  бы свежие правки;
* не более 200 открытых ожиданий на вход; лишние (самые старые) закрываются
  тем же исходом;
* устаревшее, вытесненное и неудачное ожидание не исчезает молча: оно остаётся
  в журнале с исходом, и экран показывает «не записано» с причиной — пока
  оператор не скроет блок или не пройдёт 14 дней;
* одна книга — одно ожидание: новый прогон того же файла заменяет прежнее
  ожидание, а ручной прогон книги снимает его (адверсарное ревью 06.12.2026).
"""
from __future__ import annotations

import time
from pathlib import Path

WAIT_SECONDS = 14 * 24 * 3600
CLOSED_KEEP_SECONDS = 14 * 24 * 3600   # закрытые ожидания («не записано») живут в журнале столько же
MAX_WAITS = 200
RETRY_SECONDS = 10          # как часто фоновый обход проходит лист ожидания
ATTEMPT_EVERY_SECONDS = 60  # минимум между настоящими попытками дописать одну книгу (каждая открывает Excel)
MAX_BACKOFF_SECONDS = 3600  # попытки, окончившиеся отказом до Excel, идут всё реже — до часа
EXPIRED_TEXT = "Ожидание истекло: за 14 дней книга так и не была записана"
EVICTED_TEXT = "Лист ожидания переполнен: книга не была записана"
# Тексты настоящего писателя книг (pult/enrich.py): совпадение с любым означает «книга не записана,
# потому что занята или её изменили за время прогона» — такое задание можно ждать и дописать.
# Тест сверяет каждый шаблон с исходником: формулировка изменилась — тест краснеет.
WAITABLE_TEXTS = ("книга занята", "книгу изменили, пока шло обогащение", "книгу открыли, пока шло обогащение")

SCHEMA = """CREATE TABLE IF NOT EXISTS enrichment_waits(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile TEXT NOT NULL,
    created REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_attempt REAL,
    last_reason TEXT,
    done REAL,
    outcome TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    employee TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL)"""

COLUMNS = "id,created,attempts,last_attempt,last_reason,done,outcome,payload,failures"


def busy_reason(message) -> bool:
    """True, если книга не записана потому, что занята (или её изменили или открыли во время
    прогона), а не из-за другой ошибки: такое задание можно ждать и дописать."""
    text = str(message or "").lower()
    return any(part in text for part in WAITABLE_TEXTS)


def retry_delay(item: dict) -> int:
    """Пауза до следующей настоящей попытки дописать книгу: не меньше ATTEMPT_EVERY_SECONDS;
    после ряда отказов не про занятую книгу (сервер недоступен, нет карты полей) — вдвое
    дольше за каждый, до MAX_BACKOFF_SECONDS."""
    return min(ATTEMPT_EVERY_SECONDS * 2 ** min(int(item.get("failures") or 0), 6), MAX_BACKOFF_SECONDS)


class Waits:
    """Лист ожидания занятых книг одного входа (профиля пульта)."""

    def __init__(self, journal, codec=None):
        # journal — журнал задач пульта (умеет connect/seal/open); codec нужен
        # только тестам, чтобы не зависеть от DPAPI машины.
        self.journal = journal
        self.codec = codec

    def _codec(self):
        return self.codec or self.journal

    def connect(self):
        conn = self.journal.connect()
        conn.execute(SCHEMA)
        # Таблица первой редакции (не выпускалась) жила без отдельных колонок книги, сотрудника и ряда неудач.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(enrichment_waits)")}
        for name, decl in (("path", "TEXT NOT NULL DEFAULT ''"), ("employee", "TEXT NOT NULL DEFAULT ''"),
                           ("failures", "INTEGER NOT NULL DEFAULT 0")):
            if columns and name not in columns:
                conn.execute(f"ALTER TABLE enrichment_waits ADD COLUMN {name} {decl}")
        return conn

    def add(self, profile: str, item: dict) -> int:
        """Поставить книгу в лист ожидания; возвращает номер ожидания.
        Прежнее открытое ожидание той же книги того же сотрудника заменяется: новый прогон
        принёс свежий слепок строк."""
        created = time.time()
        path = str(item.get("path") or "")
        employee = str(item.get("employee") or "")
        with self.connect() as conn:
            conn.execute("DELETE FROM enrichment_waits WHERE profile=? AND done IS NULL AND path=? AND employee=?",
                         (profile, path, employee))
            open_count = conn.execute("SELECT COUNT(*) FROM enrichment_waits WHERE profile=? AND done IS NULL",
                                      (profile,)).fetchone()[0]
            if open_count >= MAX_WAITS:
                # Самые старые уступают место — но не исчезают: уходят в «не записано» с причиной.
                conn.execute("UPDATE enrichment_waits SET done=COALESCE(done,?), outcome=?, payload='' "
                             "WHERE done IS NULL AND id IN "
                             "(SELECT id FROM enrichment_waits WHERE profile=? AND done IS NULL ORDER BY created ASC LIMIT ?)",
                             (created, self._codec().seal({"ok": False, "evicted": True, "error": EVICTED_TEXT}),
                              profile, open_count - MAX_WAITS + 1))
            sealed = self._codec().seal({**item, "created": created})
            return int(conn.execute("INSERT INTO enrichment_waits(profile,created,path,employee,payload) VALUES(?,?,?,?,?)",
                                    (profile, created, path, str(item.get("employee") or ""),
                                     sealed)).lastrowid)

    def _row(self, row) -> dict:
        out = {**self._codec().open(row[7]), "id": row[0], "created": row[1], "attempts": row[2],
               "last_attempt": row[3], "last_reason": row[4], "done": row[5], "failures": row[8]}
        if row[6]:
            out["outcome"] = self._codec().open(row[6])
        return out

    @staticmethod
    def _close_expired(conn, codec, profile: str) -> None:
        """Устаревшие ожидания закрываются с исходом, а не удаляются; закрытые, которые оператор
        уже мог видеть 14 дней, убираются — журнал не растёт бесконечно."""
        now = time.time()
        conn.execute("UPDATE enrichment_waits SET done=COALESCE(done,?), outcome=?, payload='' "
                     "WHERE profile=? AND done IS NULL AND created < ?",
                     (now, codec.seal({"ok": False, "expired": True, "error": EXPIRED_TEXT}),
                      profile, now - WAIT_SECONDS))
        conn.execute("DELETE FROM enrichment_waits WHERE profile=? AND done IS NOT NULL AND done < ?",
                     (profile, now - CLOSED_KEEP_SECONDS))

    def list(self, profile: str) -> list[dict]:
        """Открытые ожидания, старые первыми (с содержимым задания); устаревшие закрываются."""
        with self.connect() as conn:
            self._close_expired(conn, self._codec(), profile)
            rows = conn.execute(f"SELECT {COLUMNS} FROM enrichment_waits"
                                " WHERE profile=? AND done IS NULL ORDER BY created", (profile,)).fetchall()
        return [self._row(row) for row in rows]

    def summary(self, profile: str) -> list[dict]:
        """Открытые ожидания без содержимого задания — для экрана и фонового обхода."""
        with self.connect() as conn:
            self._close_expired(conn, self._codec(), profile)
            rows = conn.execute("SELECT id,created,attempts,last_attempt,last_reason,path,employee,failures "
                                "FROM enrichment_waits WHERE profile=? AND done IS NULL ORDER BY created",
                                (profile,)).fetchall()
        return [{"id": row[0], "created": row[1], "attempts": row[2], "last_attempt": row[3],
                 "last_reason": row[4], "path": row[5], "employee": row[6], "failures": row[7]} for row in rows]

    def get(self, profile: str, wait_id: int) -> dict | None:
        """Одно открытое ожидание с содержимым: разбирается только оно, а не весь лист."""
        with self.connect() as conn:
            self._close_expired(conn, self._codec(), profile)
            row = conn.execute(f"SELECT {COLUMNS} FROM enrichment_waits"
                               " WHERE profile=? AND id=? AND done IS NULL", (profile, wait_id)).fetchone()
        return self._row(row) if row else None

    def mark_attempt(self, wait_id: int, reason, counted: bool = True) -> None:
        """Отметить попытку. counted — неудача не про занятую книгу (отказ до Excel): ряд таких
        неудач увеличивает паузу до следующей попытки (retry_delay)."""
        with self.connect() as conn:
            conn.execute("UPDATE enrichment_waits SET attempts=attempts+1, "
                         "failures=CASE WHEN ? THEN failures+1 ELSE 0 END, last_attempt=?, last_reason=? WHERE id=?",
                         (1 if counted else 0, time.time(), str(reason or "")[:300], wait_id))

    def finish(self, profile: str, wait_id: int, outcome: dict | None) -> None:
        """Закрыть ожидание. outcome — итог («дописано» или причина неудачи; для неудачной отправки
        реестра доставленного — ещё и квитанцию, чтобы отправить его повторно); None — просто
        убрать из листа (по кнопке «не записывать»). Содержимое закрытого ожидания не нужно.
        Записанная книга снимает и прежние «не записано» о себе — кто бы их ни закрыл."""
        with self.connect() as conn:
            if outcome is None:
                conn.execute("DELETE FROM enrichment_waits WHERE id=? AND profile=?", (wait_id, profile))
                return
            conn.execute("UPDATE enrichment_waits SET done=?, outcome=?, payload='' WHERE id=? AND profile=?",
                         (time.time(), self._codec().seal(outcome), wait_id, profile))
            path = conn.execute("SELECT path FROM enrichment_waits WHERE id=?", (wait_id,)).fetchone()[0]
        if outcome.get("ok"):
            try:
                self.resolve_lost(profile, [path])
            except Exception:  # noqa: BLE001 — очистка предупреждения не важнее исхода записи
                pass

    def drop_open(self, profile: str, paths, active=()) -> int:
        """Снять открытые ожидания перечисленных книг (paths — разрешённые пути): книгу только что
        прогнали руками, и её прежнее ожидание несло бы старый слепок строк."""
        wanted = {str(Path(path).resolve()) for path in paths}
        with self.connect() as conn:
            rows = conn.execute("SELECT id,path FROM enrichment_waits WHERE profile=? AND done IS NULL",
                                (profile,)).fetchall()
        doomed = [row[0] for row in rows if row[0] not in active and str(Path(row[1]).resolve()) in wanted]
        if doomed:
            with self.connect() as conn:
                conn.executemany("DELETE FROM enrichment_waits WHERE id=?", [(wait_id,) for wait_id in doomed])
        return len(doomed)

    def forget_closed(self, profile: str, ids=None) -> int:
        """Убрать из «не записано» закрытые ожидания — все неудачные или перечисленные: оператор
        их видел (кнопка «Больше не показывать») либо реестр доставленного ушёл повторно."""
        with self.connect() as conn:
            if ids is None:
                cursor = conn.execute("DELETE FROM enrichment_waits WHERE profile=? AND done IS NOT NULL", (profile,))
            else:
                cursor = conn.executemany("DELETE FROM enrichment_waits WHERE profile=? AND done IS NOT NULL AND id=?",
                                          [(profile, int(wait_id)) for wait_id in ids])
            return max(0, cursor.rowcount)

    def resolve_lost(self, profile: str, paths) -> int:
        """Убрать из «не записано» книги, которые с тех пор записаны: предупреждение исполнено.
        Записанные без реестра доставленного остаются — реестр всё ещё не отправлен."""
        wanted = {str(Path(path).resolve()) for path in paths}
        with self.connect() as conn:
            rows = conn.execute("SELECT id,path,outcome FROM enrichment_waits WHERE profile=? AND done IS NOT NULL",
                                (profile,)).fetchall()
        doomed = []
        for wait_id, path, sealed in rows:
            outcome = self._codec().open(sealed) if sealed else None
            if str(Path(path).resolve()) in wanted and outcome and not outcome.get("ok") and not outcome.get("ledger_error"):
                doomed.append((wait_id,))
        if doomed:
            with self.connect() as conn:
                conn.executemany("DELETE FROM enrichment_waits WHERE id=?", doomed)
        return len(doomed)

    def recent(self, profile: str, limit: int = 20) -> list[dict]:
        """Последние закрытые ожидания с исходом (неудачи — то, что экран называет «не записано»).
        Содержимое задания не разбирается: экрану нужны сотрудник, книга и исход."""
        with self.connect() as conn:
            rows = conn.execute("SELECT id,created,attempts,last_attempt,last_reason,done,outcome,path,employee "
                                "FROM enrichment_waits WHERE profile=? AND done IS NOT NULL ORDER BY done DESC LIMIT ?",
                                (profile, limit)).fetchall()
        return [{"id": row[0], "created": row[1], "attempts": row[2], "last_attempt": row[3],
                 "last_reason": row[4], "done": row[5], "path": row[7], "employee": row[8],
                 "outcome": self._codec().open(row[6]) if row[6] else None} for row in rows]
