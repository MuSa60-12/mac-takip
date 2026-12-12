"""mac-takip API v0.2: Neon'daki mac ve oranlari sunar."""
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import List, Optional
from zoneinfo import ZoneInfo

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from psycopg.rows import dict_row

TR = ZoneInfo("Europe/Istanbul")
BITIS = timedelta(minutes=120)  # baslangictan 120 dk sonra mac bitmis sayilir
ODDS = [
    "ms1", "msx", "ms2", "cs1x", "cs12", "csx2",
    "au25_alt", "au25_ust", "tga_01", "tga_23", "tga_45", "tga_6p",
    "iy1", "iyx", "iy2", "kg_var", "kg_yok",
    "iyau15_alt", "iyau15_ust", "au15_alt", "au15_ust",
    "au35_alt", "au35_ust",
    "iyms_11", "iyms_1x", "iyms_12", "iyms_x1", "iyms_xx", "iyms_x2",
    "iyms_21", "iyms_2x", "iyms_22",
]
TABLO = {"acilis": "a", "kapanis": "k", "arsiv": "r"}

app = FastAPI(title="mac-takip api", version="0.2.0")
origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET"],
    allow_headers=["X-Api-Key"],
)


def yetki(x_api_key: str = Header(default="")):
    beklenen = os.environ.get("APP_TOKEN", "")
    if not beklenen:
        raise HTTPException(503, "APP_TOKEN tanimli degil")
    if not secrets.compare_digest(x_api_key.encode(), beklenen.encode()):
        raise HTTPException(401, "gecersiz anahtar")


def db():
    return psycopg.connect(
        os.environ["DATABASE_URL"],
        row_factory=dict_row,
        connect_timeout=30,
        prepare_threshold=None,
    )


def tr(dt):
    return dt.astimezone(TR).isoformat() if dt else None


def fark(a, k):
    if not a or not k:
        return None
    out = {}
    for alan in ODDS:
        x, y = a.get(alan), k.get(alan)
        if x is not None and y is not None:
            out[alan] = round(y - x, 2)
    return out


SECIM = """
select m.id, m.tarih, m.lig_id, m.ev_ad, m.dep_ad, m.lig_kodu,
       m.skor_ev, m.skor_dep,
       to_jsonb(a) - 'mac_id' - 'asama' - 'extra' as acilis,
       to_jsonb(k) - 'mac_id' - 'asama' - 'extra' as kapanis,
       to_jsonb(r) - 'mac_id' - 'asama' - 'extra' as arsiv
from matches m
left join odds_snapshots a on a.mac_id = m.id and a.asama = 'acilis'
left join odds_snapshots k on k.mac_id = m.id and k.asama = 'kapanis'
left join odds_snapshots r on r.mac_id = m.id and r.asama = 'arsiv'
"""


def ozet(r):
    skor = None
    t = r["tarih"]
    if t is not None and t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    bitti = t is not None and t <= datetime.now(timezone.utc) - BITIS