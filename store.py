"""SQLite-хранилище каталога мастеров."""
import os
import sqlite3
import time
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "masters.db")

_FIELDS = (
    "owner_id", "category", "city", "city_norm", "title", "description", "price",
    "tg_username", "phone", "link", "photo_id", "status", "search_text", "created",
    "expires", "boosted_until", "warned", "dirty",
)
_UPDATABLE = set(_FIELDS) - {"owner_id", "created"}
# Колонки, добавленные после первой версии: нужны для миграции старых баз.
_MIGRATE = {
    "expires": "INTEGER",
    "boosted_until": "INTEGER NOT NULL DEFAULT 0",
    "warned": "INTEGER NOT NULL DEFAULT 0",
    "dirty": "INTEGER NOT NULL DEFAULT 0",
}


def norm(s: str) -> str:
    """Нижний регистр, ё→е, схлопнутые пробелы. SQLite LIKE не умеет регистр для кириллицы."""
    return " ".join((s or "").lower().replace("ё", "е").split())


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@contextmanager
def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db() -> None:
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS listings(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            city TEXT NOT NULL,
            city_norm TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            price TEXT,
            tg_username TEXT,
            phone TEXT,
            link TEXT,
            photo_id TEXT,
            status TEXT NOT NULL,
            search_text TEXT NOT NULL,
            created INTEGER NOT NULL,
            expires INTEGER,
            boosted_until INTEGER NOT NULL DEFAULT 0,
            warned INTEGER NOT NULL DEFAULT 0,
            dirty INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_listings_status_cat ON listings(status, category);
        CREATE INDEX IF NOT EXISTS idx_listings_owner ON listings(owner_id);
        CREATE TABLE IF NOT EXISTS reports(
            listing_id INTEGER NOT NULL,
            reporter_id INTEGER NOT NULL,
            ts INTEGER NOT NULL,
            PRIMARY KEY(listing_id, reporter_id)
        );
        CREATE TABLE IF NOT EXISTS payments(
            charge_id TEXT PRIMARY KEY,
            listing_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            ts INTEGER NOT NULL
        );
        """)
        have = {r["name"] for r in c.execute("PRAGMA table_info(listings)")}
        for col, decl in _MIGRATE.items():
            if col not in have:
                c.execute(f"ALTER TABLE listings ADD COLUMN {col} {decl}")


def add_listing(d: dict) -> int:
    row = {k: d.get(k) for k in _FIELDS}
    row["city_norm"] = norm(row["city"])
    row["created"] = row["created"] or int(time.time())
    for k in ("boosted_until", "warned", "dirty"):
        row[k] = row[k] or 0
    with db() as c:
        cur = c.execute(
            f"INSERT INTO listings({','.join(_FIELDS)}) VALUES({','.join('?' * len(_FIELDS))})",
            tuple(row[k] for k in _FIELDS),
        )
        return cur.lastrowid


def get(listing_id: int) -> dict | None:
    with db() as c:
        r = c.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    return dict(r) if r else None


def set_status(listing_id: int, status: str) -> None:
    with db() as c:
        c.execute("UPDATE listings SET status=? WHERE id=?", (status, listing_id))


def update(listing_id: int, **fields) -> None:
    bad = set(fields) - _UPDATABLE
    if bad:
        raise ValueError(f"нельзя менять поля: {sorted(bad)}")
    if "city" in fields:
        fields["city_norm"] = norm(fields["city"])
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    with db() as c:
        c.execute(f"UPDATE listings SET {sets} WHERE id=?", (*fields.values(), listing_id))


def delete(listing_id: int) -> None:
    with db() as c:
        c.execute("DELETE FROM listings WHERE id=?", (listing_id,))
        c.execute("DELETE FROM reports WHERE listing_id=?", (listing_id,))


def by_owner(owner_id: int) -> list[dict]:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM listings WHERE owner_id=? ORDER BY id DESC", (owner_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def count_by_owner(owner_id: int) -> int:
    with db() as c:
        return c.execute("SELECT COUNT(*) FROM listings WHERE owner_id=?", (owner_id,)).fetchone()[0]


def search(category: str | None, city: str, text: str, limit: int, offset: int):
    """Только status='active' и не просроченные. Поднятые выше. Возвращает (строки, всего)."""
    now = int(time.time())
    where, params = ["status='active'", "(expires IS NULL OR expires>?)"], [now]
    if category:
        where.append("category=?")
        params.append(category)
    if norm(city):
        where.append("city_norm LIKE ? ESCAPE '\\'")
        params.append(_like(norm(city)))
    for w in norm(text).split()[:5]:
        where.append("search_text LIKE ? ESCAPE '\\'")
        params.append(_like(w))
    cond = " AND ".join(where)
    with db() as c:
        total = c.execute(f"SELECT COUNT(*) FROM listings WHERE {cond}", params).fetchone()[0]
        rows = c.execute(
            f"SELECT * FROM listings WHERE {cond} "
            "ORDER BY (boosted_until>?) DESC, id DESC LIMIT ? OFFSET ?",
            params + [now, limit, offset],
        ).fetchall()
    return [dict(r) for r in rows], total


def pending(limit: int = 10) -> list[dict]:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM listings WHERE status='pending' ORDER BY id LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def expire_due(now: int) -> list[dict]:
    """Переводит просроченные активные в 'expired', возвращает их (чтобы уведомить владельцев)."""
    with db() as c:
        rows = c.execute(
            "SELECT * FROM listings WHERE status='active' AND expires IS NOT NULL AND expires<=?",
            (now,),
        ).fetchall()
        c.execute(
            "UPDATE listings SET status='expired' WHERE status='active' "
            "AND expires IS NOT NULL AND expires<=?", (now,))
    return [dict(r) for r in rows]


def expiring_soon(now: int, within: int) -> list[dict]:
    with db() as c:
        rows = c.execute(
            "SELECT * FROM listings WHERE status='active' AND warned=0 "
            "AND expires IS NOT NULL AND expires>? AND expires<=?",
            (now, now + within),
        ).fetchall()
    return [dict(r) for r in rows]


def boost(listing_id: int, days: int) -> int | None:
    """Продлевает поднятие от большего из (сейчас, текущий конец). Возвращает новый конец."""
    r = get(listing_id)
    if not r:
        return None
    until = max(int(time.time()), r["boosted_until"] or 0) + days * 86400
    update(listing_id, boosted_until=until)
    return until


def add_payment(charge_id: str, listing_id: int, user_id: int, amount: int) -> bool:
    """False, если этот платёж уже учтён (защита от повторной доставки апдейта)."""
    with db() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO payments(charge_id, listing_id, user_id, amount, ts) VALUES(?,?,?,?,?)",
            (charge_id, listing_id, user_id, amount, int(time.time())),
        )
        return cur.rowcount == 1


def add_report(listing_id: int, reporter_id: int) -> bool:
    """True, если жалоба новая (повторная от того же человека игнорируется)."""
    with db() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO reports(listing_id, reporter_id, ts) VALUES(?,?,?)",
            (listing_id, reporter_id, int(time.time())),
        )
        return cur.rowcount == 1
