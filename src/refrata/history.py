"""The watch history: every file and link ever played, kept until the person removes it.

It lives in its own SQLite file (history.db in the data folder), not in settings.json: settings.json
is rewritten whole on every change, and the history used to be cut at 300 entries to keep that
cheap. Here each play or saved position touches one row.

Rows: path, title, first and last time played, how many times, the position and length last saved,
and whether it was watched to the end once. `key` holds the title and path folded (lower case,
no accents) for the search.
"""
import os
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, Signal, Slot

SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    path  TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    first REAL NOT NULL DEFAULT 0,
    last  REAL NOT NULL DEFAULT 0,
    plays INTEGER NOT NULL DEFAULT 0,
    pos   INTEGER NOT NULL DEFAULT 0,
    len   INTEGER NOT NULL DEFAULT 0,
    done  INTEGER NOT NULL DEFAULT 0,
    key   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS history_last ON history(last DESC);
"""
COLS = "path, title, first, last, plays, pos, len, done"
VERSION = 1   # PRAGMA user_version: a later layout upgrades the file from this number


def fold(text: str) -> str:
    """Lower case without accents: "Ação" and "acao" find each other."""
    n = unicodedata.normalize("NFKD", text or "").casefold()
    return "".join(c for c in n if not unicodedata.combining(c))


def _row(r) -> dict:
    return {"path": r[0], "title": r[1], "first": r[2], "time": r[3], "plays": r[4],
            "pos": r[5], "len": r[6], "done": bool(r[7])}


class HistoryStore:
    """SQLite behind the history. Used from the interface thread only; a write is one row and
    takes well under a millisecond (WAL, no fsync per commit)."""

    def __init__(self, path: Path | str | None):
        self.path = Path(path) if path else None
        self.fresh = self.path is None or not self.path.exists()
        self.db = self._open()

    def _connect(self):
        db = sqlite3.connect(str(self.path))
        try:
            return self._init(db)
        except sqlite3.Error:
            db.close()   # else Windows keeps the file locked and it cannot be set aside
            raise

    def _open(self):
        if self.path is None:
            return self._init(sqlite3.connect(":memory:"))
        try:
            return self._connect()
        except sqlite3.DatabaseError as exc:
            # a damaged file: keep it aside for whoever wants to look, start a new one
            print("history unreadable, starting a new one:", exc)
            try:
                os.replace(self.path, self.path.with_suffix(f".broken-{int(time.time())}.db"))
                self.fresh = True
                return self._connect()
            except (OSError, sqlite3.DatabaseError) as exc2:
                print("history kept in memory only:", exc2)
        except OSError as exc:
            print("history kept in memory only:", exc)
        self.fresh = True
        return self._init(sqlite3.connect(":memory:"))

    @staticmethod
    def _init(db):
        try:
            db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass   # read-only folder: the default journal still works
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(SCHEMA)
        db.execute("SELECT count(*) FROM history").fetchone()   # fails here on a damaged file
        if db.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            db.execute(f"PRAGMA user_version={VERSION}")
        return db

    def _write(self, sql, args=()):
        try:
            with self.db:
                return self.db.execute(sql, args)
        except sqlite3.Error as exc:
            print("history not saved:", exc)
            return None

    # -- writes ------------------------------------------------------------------------------
    def played(self, path: str, title: str, when: float | None = None):
        when = time.time() if when is None else when
        self._write(
            "INSERT INTO history(path, title, first, last, plays, key) VALUES (?, ?, ?, ?, 1, ?) "
            "ON CONFLICT(path) DO UPDATE SET title = excluded.title, last = excluded.last, "
            "plays = plays + 1, key = excluded.key",
            (path, title, when, when, fold(title + " " + path)))

    def set_position(self, path: str, pos: int, length: int, done: bool = False):
        # a length of 0 (the end of a file says "start from the top next time") keeps the one known
        self._write("UPDATE history SET pos = ?, len = CASE WHEN ? > 0 THEN ? ELSE len END, "
                    "done = done OR ? WHERE path = ?", (int(pos), int(length), int(length), int(bool(done)), path))

    def remove(self, path: str):
        self._write("DELETE FROM history WHERE path = ?", (path,))

    def clear(self):
        self._write("DELETE FROM history")

    def import_rows(self, rows: list[dict]):
        """The history settings.json kept before 2.2 (newest first)."""
        data = []
        for h in rows:
            t = float(h.get("time") or 0)
            data.append((h["path"], h.get("title") or "", t, t, 1, int(h.get("pos") or 0), int(h.get("len") or 0),
                         fold((h.get("title") or "") + " " + h["path"])))
        try:
            with self.db:
                self.db.executemany(
                    "INSERT OR IGNORE INTO history(path, title, first, last, plays, pos, len, key) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", data)
        except sqlite3.Error as exc:
            print("old history not imported:", exc)

    # -- reads -------------------------------------------------------------------------------
    def get(self, path: str) -> dict | None:
        try:
            r = self.db.execute(f"SELECT {COLS} FROM history WHERE path = ?", (path,)).fetchone()
        except sqlite3.Error:
            return None
        return _row(r) if r else None

    def _where(self, query: str):
        words = fold(query).split()
        if not words:
            return "", []
        # instr on the folded key: no wildcards to escape ("50%" and "a_b" are plain text)
        return " WHERE " + " AND ".join("instr(key, ?) > 0" for _ in words), words

    def recent(self, limit: int, offset: int = 0, query: str = "", days: bool = False) -> list[dict]:
        """Newest first. days=True adds "day" (local date, "YYYY-MM-DD"), worked out by SQLite:
        in Python it was most of the time a page of 3000 rows took to reload."""
        where, args = self._where(query)
        cols = COLS + (", CASE WHEN last > 0 THEN date(last, 'unixepoch', 'localtime') ELSE '' END" if days else "")
        try:
            rows = self.db.execute(f"SELECT {cols} FROM history{where} ORDER BY last DESC LIMIT ? OFFSET ?",
                                   (*args, int(limit), int(offset))).fetchall()
        except sqlite3.Error:
            return []
        if not days:
            return [_row(r) for r in rows]
        out = []
        for r in rows:
            d = _row(r)
            d["day"] = r[8]
            out.append(d)
        return out

    def count(self, query: str = "") -> int:
        where, args = self._where(query)
        try:
            return int(self.db.execute(f"SELECT count(*) FROM history{where}", args).fetchone()[0])
        except sqlite3.Error:
            return 0

    def close(self):
        """At exit: folds the write-ahead log back into history.db and closes it."""
        try:
            self.db.execute("PRAGMA optimize")
            self.db.close()
        except sqlite3.Error:
            pass


class HistoryModel(QAbstractListModel):
    """The recently-played shelf. Playing a file moves its card to the front and saving the
    position updates one card: the shelf's cards are not torn down and rebuilt (with their
    pictures and effects) on every track change. One role, so delegates use `modelData.*`."""

    ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []

    def roleNames(self):
        return {self.ROLE: b"modelData"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == self.ROLE and 0 <= index.row() < len(self.rows):
            return self.rows[index.row()]
        return None

    RESET_OVER = 40   # more changes than this at once: rebuild instead of row by row

    def sync(self, new: list[dict]):
        """Make the rows `new` with the fewest changes: rows that went are removed, a row played
        again moves to its new place, new rows come in, changed fields update their row. A
        delegate is never rebuilt for a row that stays (its picture would reload and the list's
        scroll position would jump)."""
        root = QModelIndex()
        want = [r["path"] for r in new]
        keep = set(want)
        have = [r["path"] for r in self.rows]
        had = set(have)
        gone = [i for i, p in enumerate(have) if p not in keep]
        moved_or_new = sum(1 for p in want if p not in had) + len(gone)
        if have and moved_or_new > self.RESET_OVER:
            self.beginResetModel()
            self.rows = list(new)
            self.endResetModel()
            return
        for i in reversed(gone):
            self.beginRemoveRows(root, i, i)
            self.rows.pop(i)
            self.endRemoveRows()
        for j, path in enumerate(want):
            if j < len(self.rows) and self.rows[j]["path"] == path:
                if self.rows[j] != new[j]:
                    self.rows[j] = new[j]
                    ix = self.index(j)
                    self.dataChanged.emit(ix, ix, [self.ROLE])
                continue
            k = next((i for i in range(j + 1, len(self.rows)) if self.rows[i]["path"] == path), -1)
            if k >= 0:
                self.beginMoveRows(root, k, k, root, j)
                self.rows.insert(j, self.rows.pop(k))
                self.endMoveRows()
                if self.rows[j] != new[j]:
                    self.rows[j] = new[j]
                    ix = self.index(j)
                    self.dataChanged.emit(ix, ix, [self.ROLE])
            else:
                self.beginInsertRows(root, j, j)
                self.rows.insert(j, new[j])
                self.endInsertRows()
        if len(self.rows) > len(new):
            self.beginRemoveRows(root, len(new), len(self.rows) - 1)
            del self.rows[len(new):]
            self.endRemoveRows()


class HistoryPageModel(HistoryModel):
    """The History page's list: everything, newest first, read from the database a page at a
    time as the list scrolls (canFetchMore/fetchMore), filtered by the search box. Whether a
    file is still there is asked on a worker thread (a network or cloud drive answers slowly)
    and comes back as `missing` on the row."""

    PAGE = 150
    DAY = Qt.ItemDataRole.UserRole + 2

    countChanged = Signal()
    queryChanged = Signal()
    _checked = Signal(object)   # {path: missing}, from the worker thread

    def __init__(self, store: HistoryStore, parent=None):
        super().__init__(parent)
        self._store = store
        self._query = ""
        self._total = 0
        self._end = False
        self._loaded = False     # nothing read until the page asks (it may never be opened)
        self._missing: dict[str, bool] = {}
        self._asking: set[str] = set()   # paths a worker is checking right now
        self._checked.connect(self._on_checked)

    def roleNames(self):
        return {self.ROLE: b"modelData", self.DAY: b"day"}

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        if not self._loaded:
            self._loaded = True
            self._load(self.PAGE, notify=False)
        return len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not (0 <= index.row() < len(self.rows)):
            return None
        r = self.rows[index.row()]
        if role == self.ROLE:
            return r
        if role == self.DAY:
            return r["day"]
        return None

    def canFetchMore(self, parent=QModelIndex()):
        return not parent.isValid() and self._loaded and not self._end

    def fetchMore(self, parent=QModelIndex()):
        if parent.isValid() or self._end:
            return
        more = self._fetch(len(self.rows), self.PAGE)
        if not more:
            self._end = True
            return
        n = len(self.rows)
        self.beginInsertRows(QModelIndex(), n, n + len(more) - 1)
        self.rows.extend(more)
        self.endInsertRows()
        self._check(more)

    def _fetch(self, offset, limit):
        rows = self._store.recent(limit, offset, self._query, days=True)
        if len(rows) < limit:
            self._end = True
        for r in rows:
            r["url"] = "://" in r["path"]
            r["missing"] = self._missing.get(r["path"], False)
        return rows

    def _load(self, n, notify=True):
        self._end = False
        rows = self._fetch(0, max(n, self.PAGE))
        if notify:
            # in place: a play moves one row to the top, a saved position changes one row; the list
            # is not rebuilt (it would jump back to the top while music plays on in the background)
            self.sync(rows)
        else:
            self.rows = rows
        total = self._store.count(self._query)
        if total != self._total:
            self._total = total
            self.countChanged.emit()
        self._check(rows)

    def _check(self, rows):
        todo = [r["path"] for r in rows
                if not r["url"] and r["path"] not in self._missing and r["path"] not in self._asking]
        if not todo:
            return
        self._asking.update(todo)

        def work():
            found = {p: not os.path.exists(p) for p in todo}
            try:
                self._checked.emit(found)
            except RuntimeError:
                pass   # the model went away meanwhile (the app closing)

        threading.Thread(target=work, daemon=True, name="history-exists").start()

    def _on_checked(self, found: dict):
        self._asking.difference_update(found)
        self._missing.update(found)
        for i, r in enumerate(self.rows):
            m = found.get(r["path"])
            if m is not None and m != r["missing"]:
                r["missing"] = m
                ix = self.index(i)
                self.dataChanged.emit(ix, ix, [self.ROLE])

    @Slot()
    def refresh(self):
        """The history changed (a play, a saved position, a removal)."""
        if self._loaded:
            self._load(len(self.rows))
        else:
            total = self._store.count(self._query)
            if total != self._total:
                self._total = total
                self.countChanged.emit()

    @Slot()
    def recheck(self):
        """Ask the disk again (a drive came back)."""
        self._missing.clear()
        if self._loaded:
            self._load(len(self.rows))

    def _get_query(self):
        return self._query

    def _set_query(self, q):
        q = q or ""
        if q != self._query:
            self._query = q
            self._loaded = True
            self._load(self.PAGE)
            self.queryChanged.emit()

    query = Property(str, _get_query, _set_query, notify=queryChanged)

    @Property(int, notify=countChanged)
    def count(self):
        if not self._loaded and self._total == 0:
            self._total = self._store.count(self._query)
        return self._total
