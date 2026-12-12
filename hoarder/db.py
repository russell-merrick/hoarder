"""SQLite catalog. Paths point at the original files."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from hoarder import genres as genre_rules
from hoarder import keys as key_rules
from hoarder import livebpm as bpm_rules
from hoarder import roles as role_rules
from hoarder import serum_meta as serum_rules
from hoarder.genres import GENRE_ORDER
from hoarder.genres import classify as classify_genres
from hoarder.genres import decode as decode_genres
from hoarder.genres import encode as encode_genres
from hoarder.genres import known_genres
from hoarder.keys import parse_key, spellings
from hoarder.livebpm import parse_bpm
from hoarder.probe import probe
from hoarder.roles import ROLE_ORDER
from hoarder.roles import classify as classify_roles
from hoarder.roles import decode as decode_roles
from hoarder.roles import encode as encode_roles
from hoarder.roles import known_roles
from hoarder.serum_meta import (
    classify_serum_category,
    classify_serum_origin,
    enrich_serum_roles,
    is_serum_ext,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  ext TEXT NOT NULL,
  root TEXT NOT NULL,
  pack TEXT NOT NULL,
  folder TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime REAL NOT NULL,
  duration REAL,
  sample_rate INTEGER,
  channels INTEGER,
  bit_depth INTEGER,
  roles TEXT NOT NULL DEFAULT '',
  genres TEXT NOT NULL DEFAULT '',
  role_add TEXT NOT NULL DEFAULT '',
  role_remove TEXT NOT NULL DEFAULT '',
  genre_add TEXT NOT NULL DEFAULT '',
  genre_remove TEXT NOT NULL DEFAULT '',
  musical_key TEXT NOT NULL DEFAULT '',
  bpm REAL,
  dupe INTEGER NOT NULL DEFAULT 0,
  favorite INTEGER NOT NULL DEFAULT 0,
  preset_category TEXT NOT NULL DEFAULT '',
  preset_origin TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS excluded_folders (
  root TEXT NOT NULL,
  folder TEXT NOT NULL,
  PRIMARY KEY (root, folder)
);
CREATE TABLE IF NOT EXISTS crates (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  session_json TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS crate_items (
  crate_id INTEGER NOT NULL REFERENCES crates(id) ON DELETE CASCADE,
  sample_id INTEGER NOT NULL REFERENCES samples(id) ON DELETE CASCADE,
  added_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (crate_id, sample_id)
);
CREATE TABLE IF NOT EXISTS kits (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  data_json TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_samples_root ON samples(root);
CREATE INDEX IF NOT EXISTS idx_samples_pack ON samples(pack);
CREATE INDEX IF NOT EXISTS idx_samples_duration ON samples(duration);
CREATE INDEX IF NOT EXISTS idx_samples_name ON samples(name);
"""

# Indexes on columns that older catalogs gain in init_db.
LATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_samples_bpm ON samples(bpm);
CREATE INDEX IF NOT EXISTS idx_samples_key ON samples(musical_key);
CREATE INDEX IF NOT EXISTS idx_samples_favorite ON samples(favorite);
"""

# Pitch, then major before minor. The leading musical_key = '' keeps blanks last.
_KEY_PITCH = """(
  CASE substr(musical_key, 1, 1)
    WHEN 'C' THEN 0 WHEN 'D' THEN 2 WHEN 'E' THEN 4 WHEN 'F' THEN 5
    WHEN 'G' THEN 7 WHEN 'A' THEN 9 WHEN 'B' THEN 11 ELSE 0 END
  + CASE
      WHEN instr(musical_key, '#') > 0 THEN 1
      WHEN instr(musical_key, 'b') > 0 THEN -1
      ELSE 0 END
)"""
_KEY_MINOR = "CASE WHEN musical_key LIKE '%m' THEN 1 ELSE 0 END"

SORTS = {
    ("name", "asc"): "name COLLATE NOCASE ASC",
    ("name", "desc"): "name COLLATE NOCASE DESC",
    ("duration", "asc"): "duration IS NULL, duration ASC",
    ("duration", "desc"): "duration IS NULL, duration DESC",
    ("pack", "asc"): "pack COLLATE NOCASE ASC, name COLLATE NOCASE ASC",
    ("pack", "desc"): "pack COLLATE NOCASE DESC, name COLLATE NOCASE ASC",
    ("size", "asc"): "size ASC",
    ("size", "desc"): "size DESC",
    ("bpm", "asc"): "bpm IS NULL, bpm ASC, name COLLATE NOCASE ASC",
    ("bpm", "desc"): "bpm IS NULL, bpm DESC, name COLLATE NOCASE ASC",
    ("key", "asc"): f"musical_key = '', {_KEY_PITCH} ASC, {_KEY_MINOR} ASC, name COLLATE NOCASE ASC",
    ("key", "desc"): f"musical_key = '', {_KEY_PITCH} DESC, {_KEY_MINOR} DESC, name COLLATE NOCASE ASC",
}

TYPE_EXTS = {
    "wav": (".wav",),
    "aif": (".aif", ".aiff"),
    "flac": (".flac",),
    "mp3": (".mp3",),
    "ogg": (".ogg", ".opus"),
    "preset": (".vstpreset", ".adv", ".fxp", ".serumpreset"),
    "serum": (".fxp", ".serumpreset"),
    "sample": (
        ".wav",
        ".aif",
        ".aiff",
        ".flac",
        ".mp3",
        ".ogg",
        ".opus",
        ".caf",
        ".rex",
        ".rx2",
    ),
}


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
        if "roles" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN roles TEXT NOT NULL DEFAULT ''")
        if "genres" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN genres TEXT NOT NULL DEFAULT ''")
        if "musical_key" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN musical_key TEXT NOT NULL DEFAULT ''")
        if "bpm" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN bpm REAL")
        if "dupe" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN dupe INTEGER NOT NULL DEFAULT 0")
        if "favorite" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
        for column in ("role_add", "role_remove", "genre_add", "genre_remove", "preset_category", "preset_origin"):
            if column not in cols:
                conn.execute(f"ALTER TABLE samples ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        crate_cols = {row[1] for row in conn.execute("PRAGMA table_info(crates)")}
        if "session_json" not in crate_cols:
            conn.execute("ALTER TABLE crates ADD COLUMN session_json TEXT NOT NULL DEFAULT ''")
        if "updated_at" not in crate_cols:
            conn.execute("ALTER TABLE crates ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        conn.executescript(LATE_INDEXES)
        conn.commit()
    finally:
        conn.close()


def backfill_roles(db_path: Path) -> None:
    """Recompute tags, key, tempo and duplicates when the rules have changed.

    Scan skips unchanged files, so this is what gets a rule change onto rows
    that are already in the catalog. With no change it returns at once.
    """
    stamp = _rules_stamp()
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'rules'").fetchone()
        if row is not None and row["value"] == stamp:
            return
        rows = conn.execute("SELECT id, path, ext, name, pack, folder FROM samples").fetchall()
        conn.executemany(
            "UPDATE samples SET roles = ?, genres = ?, musical_key = ?, bpm = ?, "
            "preset_category = ?, preset_origin = ? WHERE id = ?",
            [
                (
                    *_derived(
                        row["name"],
                        row["pack"],
                        row["folder"],
                        ext=row["ext"],
                        path=row["path"],
                    ).values(),
                    row["id"],
                )
                for row in rows
            ],
        )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('rules', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (stamp,),
        )
        conn.commit()
        mark_duplicates(conn)
    finally:
        conn.close()


def _rules_stamp() -> str:
    """Changes whenever a tag, key or tempo rule changes."""
    from hoarder import __version__

    digest = hashlib.sha1()
    for module in (role_rules, genre_rules, key_rules, bpm_rules, serum_rules):
        mod_file = getattr(module, "__file__", None)
        path = Path(mod_file) if mod_file else None
        if path is not None and path.is_file():
            digest.update(path.read_bytes())
        else:
            # Frozen PyInstaller builds load modules from PYZ archives, not .py files on disk.
            digest.update(f"{module.__name__}:{__version__}".encode("utf-8"))
    return digest.hexdigest()


def _derived(
    name: str,
    pack: str,
    folder: str,
    *,
    ext: str = "",
    path: str = "",
) -> dict[str, Any]:
    """Columns worked out from the name and folder. Order matches backfill's UPDATE."""
    roles = classify_roles(name, folder)
    genres = classify_genres(pack, folder)
    musical_key = parse_key(name, folder)
    bpm = parse_bpm(name, folder)
    preset_category = ""
    preset_origin = ""
    if is_serum_ext(ext):
        preset_category = classify_serum_category(name, folder, path=path, roles_encoded=roles)
        preset_origin = classify_serum_origin(ext, pack, folder, path=path)
        roles = enrich_serum_roles(roles, preset_category)
    return {
        "roles": roles,
        "genres": genres,
        "musical_key": musical_key,
        "bpm": bpm,
        "preset_category": preset_category,
        "preset_origin": preset_origin,
    }


def mark_duplicates(conn: sqlite3.Connection) -> None:
    """Flag every copy but one of a file saved twice: same name and size.

    The kept copy is the organized one. "Hide duplicates" shows only kept copies.
    """
    conn.execute("UPDATE samples SET dupe = 0 WHERE dupe != 0")
    conn.execute(
        """
        UPDATE samples SET dupe = 1 WHERE id IN (
          SELECT id FROM (
            SELECT id, ROW_NUMBER() OVER (
              PARTITION BY name COLLATE NOCASE, size
              ORDER BY
                CASE root WHEN 'downloads' THEN 0 WHEN 'curated' THEN 1 ELSE 2 END,
                length(folder) DESC,
                id
            ) AS rn
            FROM samples
          )
          WHERE rn > 1
        )
        """
    )
    conn.commit()


def upsert_many(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    prepared = []
    for row in rows:
        item = dict(row)
        derived = _derived(
            str(item.get("name") or ""),
            str(item.get("pack") or ""),
            str(item.get("folder") or ""),
            ext=str(item.get("ext") or ""),
            path=str(item.get("path") or ""),
        )
        for column, value in derived.items():
            if item.get(column) is None:
                item[column] = value
        prepared.append(item)
    conn.executemany(
        """
        INSERT INTO samples (
          path, name, ext, root, pack, folder, size, mtime,
          duration, sample_rate, channels, bit_depth, roles, genres, musical_key, bpm,
          preset_category, preset_origin
        ) VALUES (
          :path, :name, :ext, :root, :pack, :folder, :size, :mtime,
          :duration, :sample_rate, :channels, :bit_depth, :roles, :genres, :musical_key, :bpm,
          :preset_category, :preset_origin
        )
        ON CONFLICT(path) DO UPDATE SET
          name=excluded.name,
          ext=excluded.ext,
          root=excluded.root,
          pack=excluded.pack,
          folder=excluded.folder,
          size=excluded.size,
          mtime=excluded.mtime,
          duration=excluded.duration,
          sample_rate=excluded.sample_rate,
          channels=excluded.channels,
          bit_depth=excluded.bit_depth,
          roles=excluded.roles,
          genres=excluded.genres,
          musical_key=excluded.musical_key,
          bpm=excluded.bpm,
          preset_category=excluded.preset_category,
          preset_origin=excluded.preset_origin
        """,
        prepared,
    )
    conn.commit()


def existing_stamp(conn: sqlite3.Connection, root_id: str) -> dict[str, tuple[int, float]]:
    rows = conn.execute(
        "SELECT path, size, mtime FROM samples WHERE root = ?",
        (root_id,),
    ).fetchall()
    return {row["path"]: (row["size"], row["mtime"]) for row in rows}


def delete_missing(conn: sqlite3.Connection, root_id: str, seen: set[str]) -> None:
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS seen_paths (path TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM seen_paths")
    conn.executemany("INSERT INTO seen_paths (path) VALUES (?)", ((p,) for p in seen))
    conn.execute(
        """
        DELETE FROM samples
        WHERE root = ?
          AND path NOT IN (SELECT path FROM seen_paths)
        """,
        (root_id,),
    )
    conn.commit()


def visible_ids(guessed: str, added: str, removed: str, decode, order: tuple[str, ...]) -> list[str]:
    """Guessed tags, plus anything added by hand, minus anything removed by hand."""
    have = set(decode(guessed))
    have.difference_update(decode(removed or ""))
    have.update(decode(added or ""))
    return [item for item in order if item in have]


def set_sample_tags(
    conn: sqlite3.Connection,
    sample_id: int,
    roles: list[str],
    genres: list[str],
) -> dict[str, list[str]] | None:
    """Store the tags the user wants. The guessed columns stay untouched."""
    row = get_sample(conn, sample_id)
    if row is None:
        return None
    wanted_roles = [role for role in ROLE_ORDER if role in set(roles)]
    wanted_genres = [genre for genre in GENRE_ORDER if genre in set(genres)]
    role_add, role_remove = _overlay(decode_roles(row["roles"]), wanted_roles, encode_roles)
    genre_add, genre_remove = _overlay(decode_genres(row["genres"]), wanted_genres, encode_genres)
    conn.execute(
        """
        UPDATE samples
        SET role_add = ?, role_remove = ?, genre_add = ?, genre_remove = ?
        WHERE id = ?
        """,
        (role_add, role_remove, genre_add, genre_remove, sample_id),
    )
    conn.commit()
    return {"roles": wanted_roles, "genres": wanted_genres}


def _overlay(guessed: list[str], wanted: list[str], encode) -> tuple[str, str]:
    guess = set(guessed)
    want = set(wanted)
    return encode(want - guess), encode(guess - want)


def set_sample_favorite(
    conn: sqlite3.Connection,
    sample_id: int,
    favorite: bool,
) -> bool | None:
    """Persist whether a sample is starred. Survives rescans."""
    row = get_sample(conn, sample_id)
    if row is None:
        return None
    flag = 1 if favorite else 0
    conn.execute("UPDATE samples SET favorite = ? WHERE id = ?", (flag, sample_id))
    conn.commit()
    return bool(flag)


def get_sample(conn: sqlite3.Connection, sample_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM samples WHERE id = ?", (sample_id,)).fetchone()


def get_sample_by_path(conn: sqlite3.Connection, path: str | Path) -> sqlite3.Row | None:
    text = str(path)
    row = conn.execute("SELECT * FROM samples WHERE path = ?", (text,)).fetchone()
    if row is not None:
        return row
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = text
    row = conn.execute("SELECT * FROM samples WHERE path = ? COLLATE NOCASE", (resolved,)).fetchone()
    return row


def index_single_file(
    conn: sqlite3.Connection,
    file_path: Path,
    *,
    root_id: str,
    root_path: Path,
    pack: str | None = None,
    folder: str | None = None,
    extra_roles: list[str] | None = None,
    musical_key: str | None = None,
    bpm: float | None = None,
) -> sqlite3.Row:
    """Insert or refresh one audio file in the catalog (e.g., a fresh Resampler bounce)."""
    resolved = file_path.resolve()
    stat = resolved.stat()
    meta = probe(resolved)
    if pack is None or folder is None:
        try:
            rel = resolved.parent.relative_to(root_path.resolve())
            parts = [p for p in rel.parts if p not in {".", ""}]
            pack = pack or (parts[0] if parts else "Bounces")
            folder = folder if folder is not None else ("/".join(parts) if parts else "")
        except ValueError:
            pack = pack or "Bounces"
            folder = folder or ""
    derived = _derived(resolved.name, pack, folder, ext=resolved.suffix.lower(), path=str(resolved))
    roles_list = decode_roles(derived["roles"])
    for role in extra_roles or []:
        if role not in roles_list:
            roles_list.append(role)
    row_data: dict[str, Any] = {
        "path": str(resolved),
        "name": resolved.name,
        "ext": resolved.suffix.lower(),
        "root": root_id,
        "pack": pack,
        "folder": folder,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "duration": meta.duration,
        "sample_rate": meta.sample_rate,
        "channels": meta.channels,
        "bit_depth": meta.bit_depth,
        "roles": encode_roles(roles_list),
        "genres": derived["genres"],
        "musical_key": musical_key if musical_key is not None else derived["musical_key"],
        "bpm": bpm if bpm is not None else derived["bpm"],
        "preset_category": derived["preset_category"],
        "preset_origin": derived["preset_origin"],
    }
    upsert_many(conn, [row_data])
    saved = get_sample_by_path(conn, resolved)
    assert saved is not None
    return saved


EXCLUDED_CLAUSE = """NOT EXISTS (
  SELECT 1 FROM excluded_folders ef
  WHERE ef.root = samples.root
    AND (
      ef.folder = ''
      OR replace(samples.folder, '\\', '/') = ef.folder
      OR substr(replace(samples.folder, '\\', '/'), 1, length(ef.folder) + 1) = ef.folder || '/'
    )
)"""


def normalize_folder(folder: str) -> str:
    """Normalize a relative folder path to forward slashes with no leading/trailing slash."""
    return "/".join(part for part in (folder or "").replace("\\", "/").split("/") if part and part != ".")


def list_excluded_folders(conn: sqlite3.Connection) -> list[dict[str, str]]:
    rows = conn.execute(
        "SELECT root, folder FROM excluded_folders ORDER BY root COLLATE NOCASE ASC, folder COLLATE NOCASE ASC"
    ).fetchall()
    return [{"root": row["root"], "folder": row["folder"]} for row in rows]


def _folder_ancestors(norm: str) -> list[str]:
    if not norm:
        return []
    parts = norm.split("/")
    ancestors = [""]
    for idx in range(1, len(parts)):
        ancestors.append("/".join(parts[:idx]))
    return ancestors


def set_folder_excluded(
    conn: sqlite3.Connection,
    root_id: str,
    folder: str,
    excluded: bool,
) -> list[dict[str, str]]:
    """Persist whether a root or subfolder is excluded from Hoarder search."""
    norm = normalize_folder(folder)
    if excluded:
        conn.execute(
            "INSERT OR IGNORE INTO excluded_folders (root, folder) VALUES (?, ?)",
            (root_id, norm),
        )
        if norm == "":
            conn.execute(
                "DELETE FROM excluded_folders WHERE root = ? AND folder != ''",
                (root_id,),
            )
        else:
            conn.execute(
                "DELETE FROM excluded_folders WHERE root = ? AND substr(folder, 1, length(?) + 1) = ? || '/'",
                (root_id, norm, norm),
            )
        conn.commit()
        return list_excluded_folders(conn)

    # Re-including: remove this folder and any excluded descendants.
    conn.execute(
        "DELETE FROM excluded_folders WHERE root = ? AND folder = ?",
        (root_id, norm),
    )
    if norm == "":
        conn.execute("DELETE FROM excluded_folders WHERE root = ?", (root_id,))
    else:
        conn.execute(
            "DELETE FROM excluded_folders WHERE root = ? AND substr(folder, 1, length(?) + 1) = ? || '/'",
            (root_id, norm, norm),
        )

    # If an ancestor is excluded, split that exclusion onto the sibling branches
    # so only the re-enabled folder (and its children) becomes included.
    existing = {
        row["folder"]
        for row in conn.execute("SELECT folder FROM excluded_folders WHERE root = ?", (root_id,)).fetchall()
    }
    ancestors = _folder_ancestors(norm)
    excluded_anc = next((anc for anc in ancestors if anc in existing), None)
    if excluded_anc is not None:
        raw_folders = conn.execute(
            "SELECT DISTINCT folder FROM samples WHERE root = ?",
            (root_id,),
        ).fetchall()
        children_of: dict[str, set[str]] = {}
        for row in raw_folders:
            f = normalize_folder(row["folder"])
            if not f:
                continue
            parts = f.split("/")
            for idx in range(len(parts)):
                parent = "/".join(parts[:idx])
                child = "/".join(parts[: idx + 1])
                children_of.setdefault(parent, set()).add(child)

        chain = [*ancestors[ancestors.index(excluded_anc) :], norm]
        for idx in range(len(chain) - 1):
            parent = chain[idx]
            keep = chain[idx + 1]
            conn.execute(
                "DELETE FROM excluded_folders WHERE root = ? AND folder = ?",
                (root_id, parent),
            )
            for sibling in children_of.get(parent, ()):
                if sibling != keep:
                    conn.execute(
                        "INSERT OR IGNORE INTO excluded_folders (root, folder) VALUES (?, ?)",
                        (root_id, sibling),
                    )
    conn.commit()
    return list_excluded_folders(conn)


def _catalog_query_clause(q: str) -> tuple[str, list[Any]]:
    clauses = ["1=1"]
    params: list[Any] = []
    for word in (q or "").split():
        like = _like(word)
        clauses.append("(name LIKE ? ESCAPE '\\' OR folder LIKE ? ESCAPE '\\' OR pack LIKE ? ESCAPE '\\')")
        params.extend([like, like, like])
    return " AND ".join(clauses), params


def catalog_tree(
    conn: sqlite3.Connection,
    roots: tuple[Any, ...] | list[Any],
    *,
    q: str = "",
) -> dict[str, Any]:
    """Build a directory tree of the entire catalog with inclusion/exclusion state."""
    excluded_rows = list_excluded_folders(conn)
    excluded_set = {(item["root"], item["folder"]) for item in excluded_rows}

    def is_excluded(root_id: str, norm: str) -> bool:
        if (root_id, "") in excluded_set:
            return True
        if not norm:
            return False
        parts = norm.split("/")
        for idx in range(1, len(parts) + 1):
            if (root_id, "/".join(parts[:idx])) in excluded_set:
                return True
        return False

    where, params = _catalog_query_clause(q)
    rows = conn.execute(
        f"SELECT root, folder, COUNT(*) AS n FROM samples WHERE {where} GROUP BY root, folder",
        params,
    ).fetchall()

    root_meta: dict[str, dict[str, str]] = {}
    root_order: list[str] = []
    for root in roots:
        root_meta[root.id] = {"label": root.label, "path": str(root.path)}
        root_order.append(root.id)

    per_root_counts: dict[str, dict[str, int]] = {}
    for row in rows:
        rid = row["root"]
        if rid not in root_meta:
            root_meta[rid] = {"label": rid, "path": ""}
            root_order.append(rid)
        norm = normalize_folder(row["folder"])
        bucket = per_root_counts.setdefault(rid, {})
        bucket[norm] = bucket.get(norm, 0) + int(row["n"])

    included_total = 0
    excluded_total = 0

    def build_root(root_id: str) -> dict[str, Any]:
        nonlocal included_total, excluded_total
        counts = per_root_counts.get(root_id, {})
        nodes: dict[str, dict[str, Any]] = {
            "": {
                "name": root_meta[root_id]["label"],
                "root": root_id,
                "folder": "",
                "path": root_meta[root_id]["path"],
                "direct_count": 0,
                "count": 0,
                "excluded": False,
                "partial": False,
                "children": {},
            }
        }
        for norm, cnt in counts.items():
            if not norm:
                nodes[""]["direct_count"] += cnt
            else:
                parts = norm.split("/")
                for idx in range(len(parts)):
                    path_key = "/".join(parts[: idx + 1])
                    if path_key not in nodes:
                        parent_key = "/".join(parts[:idx])
                        node = {
                            "name": parts[idx],
                            "root": root_id,
                            "folder": path_key,
                            "direct_count": 0,
                            "count": 0,
                            "excluded": False,
                            "partial": False,
                            "children": {},
                        }
                        nodes[path_key] = node
                        nodes[parent_key]["children"][path_key] = node
                nodes[norm]["direct_count"] += cnt

        def finalize(node: dict[str, Any]) -> tuple[int, bool, bool]:
            nonlocal included_total, excluded_total
            folder = node["folder"]
            node_excluded = is_excluded(root_id, folder)
            direct = node["direct_count"]
            if direct:
                if node_excluded:
                    excluded_total += direct
                else:
                    included_total += direct
            total = direct
            any_excluded = node_excluded
            any_included = (not node_excluded) and (direct > 0)
            child_list = sorted(node["children"].values(), key=lambda c: c["name"].lower())
            for child in child_list:
                c_total, c_any_excl, c_any_incl = finalize(child)
                total += c_total
                if c_any_excl:
                    any_excluded = True
                if c_any_incl:
                    any_included = True
            node["count"] = total
            node["excluded"] = node_excluded
            node["partial"] = (not node_excluded) and any_excluded
            node["children"] = child_list
            return total, any_excluded, any_included

        root_node = nodes[""]
        finalize(root_node)
        return root_node

    tree_roots = [build_root(rid) for rid in root_order]
    if q.strip():
        tree_roots = [node for node in tree_roots if node["count"] > 0]
    return {
        "excluded": excluded_rows,
        "included_samples": included_total,
        "excluded_samples": excluded_total,
        "roots": tree_roots,
    }


def catalog_folder_samples(
    conn: sqlite3.Connection,
    root_id: str,
    folder: str,
    *,
    q: str = "",
    limit: int = 1000,
) -> tuple[int, list[sqlite3.Row]]:
    """Direct samples in one directory (including excluded directories, for the viewer)."""
    norm = normalize_folder(folder)
    q_where, q_params = _catalog_query_clause(q)
    total = conn.execute(
        f"SELECT COUNT(*) AS n FROM samples WHERE root = ? AND replace(folder, '\\', '/') = ? AND {q_where}",
        [root_id, norm, *q_params],
    ).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT id, name, ext, root, pack, folder, path, size, duration,
               sample_rate, channels, bit_depth, roles, genres,
               role_add, role_remove, genre_add, genre_remove, musical_key, bpm, favorite,
               preset_category, preset_origin
        FROM samples
        WHERE root = ? AND replace(folder, '\\', '/') = ? AND {q_where}
        ORDER BY name COLLATE NOCASE ASC
        LIMIT ?
        """,
        [root_id, norm, *q_params, limit],
    ).fetchall()
    return int(total), rows


def counts_by_root(conn: sqlite3.Connection, *, include_excluded: bool = False) -> dict[str, int]:
    where = "" if include_excluded else f"WHERE {EXCLUDED_CLAUSE}"
    rows = conn.execute(f"SELECT root, COUNT(*) AS n FROM samples {where} GROUP BY root").fetchall()
    return {row["root"]: row["n"] for row in rows}


def query_samples(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    root: str = "",
    pack: str = "",
    kind: str = "",
    min_sec: float | None = None,
    max_sec: float | None = None,
    min_bpm: float | None = None,
    max_bpm: float | None = None,
    key: str = "",
    roles: str = "",
    exclude_roles: str = "",
    genres: str = "",
    exclude_genres: str = "",
    unique_names: bool = False,
    favorites_only: bool = False,
    sort: str = "name",
    direction: str = "asc",
    seed: int | None = None,
    limit: int = 80,
    offset: int = 0,
) -> tuple[int, list[sqlite3.Row]]:
    where, params = _where(
        q,
        root,
        pack,
        kind,
        min_sec,
        max_sec,
        roles,
        genres,
        exclude_genres,
        min_bpm,
        max_bpm,
        key,
        favorites_only,
        exclude_roles,
    )
    if unique_names:
        where += " AND dupe = 0"
    order_params: list[Any] = []
    if sort == "shuffle":
        shuffle_seed = int(seed) if seed is not None else 1
        order = "(((id + ?) * 2654435761) & 2147483647), id"
        order_params.append(shuffle_seed)
    else:
        order = SORTS.get((sort, direction), SORTS[("name", "asc")])
    total = conn.execute(
        f"SELECT COUNT(*) AS n FROM samples WHERE {where}",
        params,
    ).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT id, name, ext, root, pack, folder, path, size, duration,
               sample_rate, channels, bit_depth, roles, genres,
               role_add, role_remove, genre_add, genre_remove, musical_key, bpm, favorite,
               preset_category, preset_origin
        FROM samples
        WHERE {where}
        ORDER BY {order}
        LIMIT ? OFFSET ?
        """,
        [*params, *order_params, limit, offset],
    ).fetchall()
    return int(total), rows


def random_sample(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    root: str = "",
    pack: str = "",
    kind: str = "",
    min_sec: float | None = None,
    max_sec: float | None = None,
    min_bpm: float | None = None,
    max_bpm: float | None = None,
    key: str = "",
    roles: str = "",
    exclude_roles: str = "",
    genres: str = "",
    exclude_genres: str = "",
    unique_names: bool = False,
    favorites_only: bool = False,
    exclude_id: int | None = None,
) -> sqlite3.Row | None:
    where, params = _where(
        q,
        root,
        pack,
        kind,
        min_sec,
        max_sec,
        roles,
        genres,
        exclude_genres,
        min_bpm,
        max_bpm,
        key,
        favorites_only,
        exclude_roles,
    )
    if unique_names:
        where += " AND dupe = 0"
    cols = (
        "id, name, ext, root, pack, folder, path, size, duration, "
        "sample_rate, channels, bit_depth, roles, genres, "
        "role_add, role_remove, genre_add, genre_remove, musical_key, bpm, favorite, "
        "preset_category, preset_origin"
    )
    if exclude_id is not None:
        row = conn.execute(
            f"SELECT {cols} FROM samples WHERE {where} AND id != ? ORDER BY RANDOM() LIMIT 1",
            [*params, exclude_id],
        ).fetchone()
        if row is not None:
            return row
    return conn.execute(
        f"SELECT {cols} FROM samples WHERE {where} ORDER BY RANDOM() LIMIT 1",
        params,
    ).fetchone()


def _where(
    q: str,
    root: str,
    pack: str,
    kind: str,
    min_sec: float | None,
    max_sec: float | None,
    roles: str = "",
    genres: str = "",
    exclude_genres: str = "",
    min_bpm: float | None = None,
    max_bpm: float | None = None,
    key: str = "",
    favorites_only: bool = False,
    exclude_roles: str = "",
) -> tuple[str, list[Any]]:
    clauses = ["1=1", EXCLUDED_CLAUSE]
    params: list[Any] = []
    # Every word must appear somewhere in the name, folder or pack, in any order.
    # The full path is left out: its drive and root folders match every file.
    for word in q.split():
        like = _like(word)
        clauses.append("(name LIKE ? ESCAPE '\\' OR folder LIKE ? ESCAPE '\\' OR pack LIKE ? ESCAPE '\\')")
        params.extend([like, like, like])
    if root:
        clauses.append("root = ?")
        params.append(root)
    if pack:
        clauses.append("pack = ?")
        params.append(pack)
    if kind in TYPE_EXTS:
        marks = ",".join("?" for _ in TYPE_EXTS[kind])
        clauses.append(f"ext IN ({marks})")
        params.extend(TYPE_EXTS[kind])
    if min_sec is not None:
        clauses.append("duration >= ?")
        params.append(min_sec)
    if max_sec is not None:
        clauses.append("duration <= ?")
        params.append(max_sec)
    if min_bpm is not None:
        clauses.append("bpm >= ?")
        params.append(min_bpm)
    if max_bpm is not None:
        clauses.append("bpm <= ?")
        params.append(max_bpm)
    names = spellings(key)
    if names:
        clauses.append(f"musical_key IN ({','.join('?' for _ in names)})")
        params.extend(names)
    for role in known_roles(roles):
        clauses.append(_carries("roles", "role_add", "role_remove"))
        params.extend([f"% {role} %", f"% {role} %", f"% {role} %"])
    for role in known_roles(exclude_roles):
        clauses.append(f"NOT {_carries('roles', 'role_add', 'role_remove')}")
        params.extend([f"% {role} %", f"% {role} %", f"% {role} %"])
    for genre in known_genres(genres):
        clauses.append(_carries("genres", "genre_add", "genre_remove"))
        params.extend([f"% {genre} %", f"% {genre} %", f"% {genre} %"])
    for genre in known_genres(exclude_genres):
        clauses.append(f"NOT {_carries('genres', 'genre_add', 'genre_remove')}")
        params.extend([f"% {genre} %", f"% {genre} %", f"% {genre} %"])
    if favorites_only:
        clauses.append("favorite = 1")
    return " AND ".join(clauses), params


def _carries(guessed: str, added: str, removed: str) -> str:
    """True when a tag is guessed and not removed, or added by hand."""
    return f"(({guessed} LIKE ? AND {removed} NOT LIKE ?) OR {added} LIKE ?)"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def list_crates(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.id, c.name, c.created_at, c.session_json, c.updated_at,
               COUNT(ci.sample_id) AS count
        FROM crates c
        LEFT JOIN crate_items ci ON ci.crate_id = c.id
        GROUP BY c.id
        ORDER BY c.name COLLATE NOCASE ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        raw_session = row["session_json"] or ""
        meta: dict[str, Any] = {}
        if raw_session:
            try:
                parsed = json.loads(raw_session)
                if isinstance(parsed, dict):
                    meta = {
                        "bpm": parsed.get("bpm"),
                        "key": parsed.get("key"),
                        "style": parsed.get("style"),
                        "bars": parsed.get("bars"),
                        "track_count": len(parsed.get("track_order") or []),
                        "has_progression": bool(parsed.get("progression")),
                    }
            except json.JSONDecodeError:
                pass
        out.append(
            {
                "id": int(row["id"]),
                "name": row["name"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"] or row["created_at"],
                "count": int(row["count"]),
                "has_session": bool(raw_session),
                "session_meta": meta,
            }
        )
    return out


def get_crate(conn: sqlite3.Connection, crate_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name, created_at, session_json, updated_at FROM crates WHERE id = ?",
        (int(crate_id),),
    ).fetchone()
    if row is None:
        return None
    session = None
    if row["session_json"]:
        try:
            parsed = json.loads(row["session_json"])
            if isinstance(parsed, dict):
                session = parsed
        except json.JSONDecodeError:
            session = None
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"] or row["created_at"],
        "session": session,
    }


def set_crate_session(
    conn: sqlite3.Connection,
    crate_id: int,
    session: dict[str, Any],
    *,
    sync_paths: list[str] | None = None,
) -> dict[str, Any] | None:
    """Attach a Reroll session to a Bundle and optionally sync its catalog items."""
    row = conn.execute("SELECT id, name FROM crates WHERE id = ?", (int(crate_id),)).fetchone()
    if row is None:
        return None
    payload = json.dumps(session, ensure_ascii=False)
    conn.execute(
        "UPDATE crates SET session_json = ?, updated_at = datetime('now') WHERE id = ?",
        (payload, int(crate_id)),
    )
    if sync_paths is not None:
        ids: list[int] = []
        seen: set[int] = set()
        for raw_path in sync_paths:
            if not raw_path:
                continue
            sample = get_sample_by_path(conn, raw_path)
            if sample is not None:
                sid = int(sample["id"])
                if sid not in seen:
                    seen.add(sid)
                    ids.append(sid)
        for sid in ids:
            conn.execute(
                "INSERT OR IGNORE INTO crate_items (crate_id, sample_id) VALUES (?, ?)",
                (int(crate_id), sid),
            )
    conn.commit()
    return get_crate(conn, crate_id)


def list_kits(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, name, data_json, updated_at FROM kits ORDER BY name COLLATE NOCASE ASC"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            data = json.loads(row["data_json"])
        except json.JSONDecodeError:
            data = {}
        out.append(
            {
                "id": int(row["id"]),
                "name": row["name"],
                "data": data,
                "updated_at": row["updated_at"],
            }
        )
    return out


def save_kit(conn: sqlite3.Connection, name: str, data: dict[str, Any]) -> dict[str, Any]:
    cleaned = " ".join((name or "").strip().split())
    if not cleaned:
        raise ValueError("kit name cannot be empty")
    blob = json.dumps(data, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO kits (name, data_json, updated_at)
        VALUES (?, ?, datetime('now'))
        ON CONFLICT(name) DO UPDATE SET
          data_json = excluded.data_json,
          updated_at = datetime('now')
        """,
        (cleaned, blob),
    )
    conn.commit()
    row = conn.execute("SELECT id, name, data_json, updated_at FROM kits WHERE name = ?", (cleaned,)).fetchone()
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "data": json.loads(row["data_json"]),
        "updated_at": row["updated_at"],
    }


def delete_kit(conn: sqlite3.Connection, name: str) -> bool:
    cur = conn.execute("DELETE FROM kits WHERE name = ?", (name,))
    conn.commit()
    return cur.rowcount > 0


def create_crate(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    cleaned = " ".join((name or "").strip().split())
    if not cleaned:
        raise ValueError("crate name cannot be empty")
    conn.execute("INSERT OR IGNORE INTO crates (name) VALUES (?)", (cleaned,))
    conn.commit()
    row = conn.execute(
        "SELECT id, name, created_at FROM crates WHERE name = ?", (cleaned,)
    ).fetchone()
    return {"id": int(row["id"]), "name": row["name"], "created_at": row["created_at"]}


def delete_crate(conn: sqlite3.Connection, crate_id: int) -> bool:
    conn.execute("DELETE FROM crate_items WHERE crate_id = ?", (int(crate_id),))
    cur = conn.execute("DELETE FROM crates WHERE id = ?", (int(crate_id),))
    conn.commit()
    return cur.rowcount > 0


def add_to_crate(conn: sqlite3.Connection, crate_id: int, sample_id: int) -> bool:
    crate = conn.execute("SELECT id FROM crates WHERE id = ?", (int(crate_id),)).fetchone()
    sample = conn.execute("SELECT id FROM samples WHERE id = ?", (int(sample_id),)).fetchone()
    if crate is None or sample is None:
        return False
    conn.execute(
        "INSERT OR IGNORE INTO crate_items (crate_id, sample_id) VALUES (?, ?)",
        (int(crate_id), int(sample_id)),
    )
    conn.commit()
    return True


def remove_from_crate(conn: sqlite3.Connection, crate_id: int, sample_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM crate_items WHERE crate_id = ? AND sample_id = ?",
        (int(crate_id), int(sample_id)),
    )
    conn.commit()
    return cur.rowcount > 0


def get_crate_items(conn: sqlite3.Connection, crate_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT s.id, s.name, s.ext, s.root, s.pack, s.folder, s.path, s.size, s.duration,
               s.sample_rate, s.channels, s.bit_depth, s.roles, s.genres,
               s.role_add, s.role_remove, s.genre_add, s.genre_remove,
               s.musical_key, s.bpm, s.favorite, s.preset_category, s.preset_origin
        FROM crate_items ci
        JOIN samples s ON s.id = ci.sample_id
        WHERE ci.crate_id = ?
        ORDER BY ci.added_at ASC, s.name COLLATE NOCASE ASC
        """,
        (int(crate_id),),
    ).fetchall()
