"""mac-takip API v0.3: Neon'daki mac ve oranlari sunar."""
import json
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

app = FastAPI(title="mac-takip api", version="0.3.0")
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
    if bitti and r["skor_ev"] is not None and r["skor_dep"] is not None:
        skor = [r["skor_ev"], r["skor_dep"]]
    return {
        "id": r["id"],
        "tarih": tr(r["tarih"]),
        "lig_id": r["lig_id"],
        "lig_kodu": r["lig_kodu"],
        "ev": r["ev_ad"],
        "dep": r["dep_ad"],
        "skor": skor,
        "bitti": bitti,
        "acilis": r["acilis"],
        "kapanis": r["kapanis"],
        "arsiv": r["arsiv"],
    }


def sayi_oku(s):
    if s == "":
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        raise HTTPException(400, "oran min/max sayi olmali")


@app.get("/saglik")
def saglik():
    return {"durum": "ok"}


@app.get("/durum", dependencies=[Depends(yetki)])
def durum():
    sql = """
    select
      (select count(*) from matches) as maclar,
      (select count(*) from odds_snapshots where asama = 'acilis') as acilis,
      (select count(*) from odds_snapshots where asama = 'kapanis') as kapanis,
      (select count(*) from odds_snapshots where asama = 'arsiv') as arsiv,
      (select max(alinma) from odds_snapshots where asama = 'acilis') as son_acilis,
      (select max(alinma) from odds_snapshots where asama = 'kapanis') as son_kapanis,
      (select max(guncelleme) from matches) as son_guncelleme
    """
    with db() as c:
        r = c.execute(sql).fetchone()
    for k in ("son_acilis", "son_kapanis", "son_guncelleme"):
        r[k] = tr(r[k])
    return r


@app.get("/ligler", dependencies=[Depends(yetki)])
def ligler():
    with db() as c:
        rows = c.execute(
            "select lig_kodu, count(*) as mac from matches group by 1 order by 2 desc, 1"
        ).fetchall()
    return rows


@app.get("/lig-listesi", dependencies=[Depends(yetki)])
def lig_listesi():
    """Lig kodu bazinda liste: en sik gecen ad ve ulke ile birlikte."""
    sql = """
    select m.lig_kodu,
           mode() within group (order by l.ad) as ad,
           mode() within group (order by l.ulke) as ulke,
           count(*) as mac
    from matches m
    left join leagues l on l.id = m.lig_id
    group by m.lig_kodu
    order by mac desc, m.lig_kodu
    """
    with db() as c:
        rows = c.execute(sql).fetchall()
    return rows


@app.get("/maclar", dependencies=[Depends(yetki)])
def maclar(
    bas: Optional[date] = None,
    bit: Optional[date] = None,
    lig: List[str] = Query(default=[]),
    lig_id: List[int] = Query(default=[]),
    oran: List[str] = Query(default=[]),
    oran_alan: Optional[str] = None,
    oran_asama: str = Query("acilis", pattern="^(acilis|kapanis|arsiv)$"),
    oran_min: Optional[float] = None,
    oran_max: Optional[float] = None,
    sira: str = Query("eski", pattern="^(eski|yeni)$"),
    limit: int = Query(200, ge=1, le=1000),
):
    bas = bas or datetime.now(TR).date()
    bit = bit or bas
    if bit < bas:
        raise HTTPException(400, "bit, bas'tan once olamaz")
    kosul = [
        "m.tarih >= ((%s::date)::timestamp at time zone 'Europe/Istanbul')",
        "m.tarih < ((%s::date + 1)::timestamp at time zone 'Europe/Istanbul')",
    ]
    par = [bas, bit]
    if lig:
        kosul.append("m.lig_kodu = any(%s)")
        par.append(lig)
    if lig_id:
        kosul.append("m.lig_id = any(%s)")
        par.append(lig_id)
    tablo = TABLO[oran_asama]
    if oran_alan:
        if oran_alan not in ODDS:
            raise HTTPException(400, "bilinmeyen oran alani")
        if oran_min is not None:
            kosul.append(f"{tablo}.{oran_alan} >= %s")
            par.append(oran_min)
        if oran_max is not None:
            kosul.append(f"{tablo}.{oran_alan} <= %s")
            par.append(oran_max)
    # Coklu oran filtresi: oran=alan:min:max (min veya max bos birakilabilir)
    for f in oran:
        parca = f.split(":")
        if len(parca) != 3 or parca[0] not in ODDS:
            raise HTTPException(400, "oran bicimi: alan:min:max")
        alan = parca[0]
        lo, hi = sayi_oku(parca[1]), sayi_oku(parca[2])
        if lo is not None:
            kosul.append(f"{tablo}.{alan} >= %s")
            par.append(lo)
        if hi is not None:
            kosul.append(f"{tablo}.{alan} <= %s")
            par.append(hi)
    # sira=eski: eskiden yeniye (varsayilan), sira=yeni: yeniden eskiye (limit en yeni maclari tutar)
    yon = "desc" if sira == "yeni" else "asc"
    sql = (SECIM + " where " + " and ".join(kosul)
           + f" order by m.tarih {yon}, m.id {yon} limit %s")
    par.append(limit)
    with db() as c:
        rows = c.execute(sql, par).fetchall()
    return {"adet": len(rows), "maclar": [ozet(r) for r in rows]}


EK = """
select m.iy_ev, m.iy_dep, m.sezon, l.ad as lig_ad, l.ulke as lig_ulke
from matches m
left join leagues l on l.id = m.lig_id
where m.id = %s
"""


def sov_sira(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def pazar_listesi(c, detay):
    """match_detail JSON'unu pazar adlari ve sonuc adlariyla acik liste yapar.
    detay: {"tip": {"cizgi": [oran1, oran2, ...]}} (oran sirasi = sonuc no - 1)."""
    if isinstance(detay, str):
        detay = json.loads(detay)
    if not detay:
        return []
    tipler = sorted({int(t) for t in detay if str(t).lstrip("-").isdigit()})
    if not tipler:
        return []
    adlar = {
        r["type_id"]: r["ad"]
        for r in c.execute(
            "select type_id, ad from market_types where type_id = any(%s)", [tipler]
        )
    }
    sonuc_ad = {
        (r["type_id"], r["outcome_no"]): r["outcome"]
        for r in c.execute(
            "select type_id, outcome_no, outcome from market_outcomes "
            "where type_id = any(%s)", [tipler]
        )
    }
    out = []
    for t in tipler:
        ham = detay.get(str(t)) or {}
        satirlar = []
        for sov, oranlar in sorted(ham.items(), key=lambda x: sov_sira(x[0])):
            sonuclar = [
                {"no": i, "ad": sonuc_ad.get((t, i)), "oran": o}
                for i, o in enumerate(oranlar, 1)
                if o is not None
            ]
            if sonuclar:
                satirlar.append({"sov": sov, "sonuclar": sonuclar})
        if satirlar:
            out.append({"tip": t, "ad": adlar.get(t) or f"Pazar {t}", "satirlar": satirlar})
    return out


@app.get("/mac/{mac_id}", dependencies=[Depends(yetki)])
def mac(mac_id: int):
    with db() as c:
        r = c.execute(SECIM + " where m.id = %s", [mac_id]).fetchone()
        if not r:
            raise HTTPException(404, "mac bulunamadi")
        ek = c.execute(EK, [mac_id]).fetchone() or {}
        d = c.execute("select detay from match_detail where mac_id = %s", [mac_id]).fetchone()
        pazarlar = pazar_listesi(c, d["detay"] if d else None)
    o = ozet(r)
    o["fark"] = fark(r["acilis"], r["kapanis"])
    o["lig_ad"] = ek.get("lig_ad")
    o["lig_ulke"] = ek.get("lig_ulke")
    o["sezon"] = ek.get("sezon")
    iy_ev, iy_dep = ek.get("iy_ev"), ek.get("iy_dep")
    # yari sonu skoru yalnizca mac bittiyse gosterilir (ana skorla ayni kural)
    o["iy"] = [iy_ev, iy_dep] if o["skor"] and iy_ev is not None and iy_dep is not None else None
    o["pazarlar"] = pazarlar
    return o
