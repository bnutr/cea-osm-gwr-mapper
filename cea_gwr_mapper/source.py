"""Read public BFS MADD exports by field name. No network access for local files."""

from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
import csv
import re
import sqlite3
import tempfile
import zipfile

import pandas as pd
import requests

REQUIRED = {"EGID", "GKODE", "GKODN", "GSTAT"}
FIELDS = REQUIRED | set(
    "GKAT GKLAS GBAUJ GBAUP GAREA GASTW GWAERZH1 GENH1 GWAERZH2 GENH2 "
    "GWAERZW1 GENW1 GWAERZW2 GENW2 GEXPDAT".split()
)
BUILDING_FILE = "gebaeude_batiment_edificio.csv"
CANTONS = set("ag ai ar be bl bs fr ge gl gr ju lu ne nw ow sg sh so sz tg ti ur vd vs zg zh".split())


def _columns(names):
    names = {str(n).strip().upper() for n in names}
    missing = REQUIRED - names
    if missing:
        raise ValueError(f"Missing GWR building fields: {sorted(missing)}")
    return FIELDS & names


def source_path(local, code, cache):
    if local:
        path = Path(local).expanduser()
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    code = str(code or "").strip().lower()
    if code not in CANTONS and not re.fullmatch(r"[1-9][0-9]{0,3}", code):
        raise ValueError("Select a local GWR file or enter a canton or BFS municipality number.")
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{code}-{date.today()}.zip"
    if path.is_file():
        return path
    url = f"https://public.madd.bfs.admin.ch/{code}.zip"
    print(f"Downloading {url}")
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        archive = Path(tmp) / "download.zip"
        with requests.get(url, stream=True, timeout=(10, 120)) as response:
            response.raise_for_status()
            with archive.open("wb") as target:
                for chunk in response.iter_content(1024 * 1024):
                    target.write(chunk)
        with _table(archive) as stream:
            _columns(stream.readline().decode("utf-8-sig").strip().split("\t"))
        archive.replace(path)
    return path


@contextmanager
def _table(path):
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if Path(n).name.lower() == BUILDING_FILE]
            if len(names) != 1:
                raise ValueError(f"Expected one {BUILDING_FILE} in the GWR archive.")
            with archive.open(names[0]) as stream:
                yield stream
    else:
        with path.open("rb") as stream:
            yield stream


def read_buildings(path, bounds):
    """Filter existing buildings to the zone extent, in Swiss LV95 metres."""
    x0, y0, x1, y1 = map(float, bounds)
    if path.suffix.lower() == ".sqlite":
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            columns = _columns(r[1] for r in db.execute("PRAGMA table_info(building)"))
            # Only identifiers from the fixed allowlist above enter this query.
            query = (f"SELECT {', '.join(sorted(columns))} FROM building "
                     "WHERE GSTAT = 1004 AND GKODE BETWEEN ? AND ? AND GKODN BETWEEN ? AND ?")
            result = pd.read_sql_query(query, db, params=[x0, x1, y0, y1])
            result.columns = result.columns.str.upper()
    else:
        parts = []
        with _table(path) as stream, pd.read_csv(
            stream, encoding="utf-8-sig", sep="\t", quoting=csv.QUOTE_NONE,
            usecols=lambda col: col.strip().upper() in FIELDS, dtype=str, chunksize=50000
        ) as frames:
            for frame in frames:
                frame.columns = frame.columns.str.strip().str.upper()
                _columns(frame.columns)
                x, y, status = (pd.to_numeric(frame[c], errors="coerce")
                                for c in ("GKODE", "GKODN", "GSTAT"))
                parts.append(frame.loc[x.between(x0, x1) & y.between(y0, y1) & status.eq(1004)].copy())
        result = pd.concat(parts, ignore_index=True)
    result = result.reindex(columns=sorted(FIELDS))
    for col in FIELDS - {"GEXPDAT"}:
        result[col] = pd.to_numeric(result[col], errors="coerce")
    result = result.dropna(subset=["GKODE", "GKODN", "EGID"]).copy()
    if not result.EGID.gt(0).all() or not result.EGID.mod(1).eq(0).all():
        raise ValueError("Invalid EGID in the building table.")
    result["EGID"] = result.EGID.astype("int64")
    if result.EGID.duplicated().any():
        raise ValueError("Duplicate EGIDs in the building table. Use the building-level export.")
    return result.reset_index(drop=True)
