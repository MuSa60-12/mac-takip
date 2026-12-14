"""mac-takip API v0.4: Neon'daki mac ve oranlari sunar, yapay zeka analizi ve bulten cekme tetigi."""
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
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


def kolon(asama, alan):
    """Oran filtresi icin SQL ifadesi. Arsiv oranlari kapanis sayilir:
    arsiv varsa o, yoksa botun kapanis kaydi kullanilir."""
    if asama == "acilis":
        return f"a.{alan}"
    return f"(case when r.mac_id is not null then r.{alan} else k.{alan} end)"


app = FastAPI(title="mac-takip api", version="0.4.0")
origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_methods=["GET", "POST"],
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
       (case when r.mac_id is not null then to_jsonb(r) else to_jsonb(k) end)
         - 'mac_id' - 'asama' - 'extra' as kapanis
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
    if oran_alan:
        if oran_alan not in ODDS:
            raise HTTPException(400, "bilinmeyen oran alani")
        if oran_min is not None:
            kosul.append(f"{kolon(oran_asama, oran_alan)} >= %s")
            par.append(oran_min)
        if oran_max is not None:
            kosul.append(f"{kolon(oran_asama, oran_alan)} <= %s")
            par.append(oran_max)
    # Coklu oran filtresi: oran=alan:min:max (min veya max bos birakilabilir)
    for f in oran:
        parca = f.split(":")
        if len(parca) != 3 or parca[0] not in ODDS:
            raise HTTPException(400, "oran bicimi: alan:min:max")
        alan = parca[0]
        lo, hi = sayi_oku(parca[1]), sayi_oku(parca[2])
        if lo is not None:
            kosul.append(f"{kolon(oran_asama, alan)} >= %s")
            par.append(lo)
        if hi is not None:
            kosul.append(f"{kolon(oran_asama, alan)} <= %s")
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


# ---------------------------------------------------------------- yapay zeka analizi
def _int_env(ad, varsayilan):
    try:
        return int(os.environ.get(ad, "") or varsayilan)
    except ValueError:
        return varsayilan


ANALIZ_MODEL = os.environ.get("ANALIZ_MODEL", "") or "gemini-2.5-flash"
ANALIZ_LIMIT = _int_env("ANALIZ_GUNLUK_LIMIT", 60)  # gunde en fazla bu kadar yeni analiz
ANALIZ_ONBELLEK = OrderedDict()
ANALIZ_SAYAC = {"gun": None, "adet": 0}
ANA_PAZAR = [
    "ms1", "msx", "ms2", "cs1x", "cs12", "csx2",
    "au15_alt", "au15_ust", "au25_alt", "au25_ust", "au35_alt", "au35_ust",
    "kg_var", "kg_yok", "iy1", "iyx", "iy2",
]
ANALIZ_SISTEM = (
    "Sen futbol oranlarini istatistiksel olarak yorumlayan bir analistsin. "
    "Yalnizca sana verilen sayilara dayan, sayi uydurma, verilmeyen bilgiyi (sakatlik, form, hava) bilmiyormus gibi davran. "
    "Kesin sonuc tahmini verme, olasilik ve belirsizlik dili kullan, bahis tavsiyesi verme. "
    "Turkce yaz, toplam en fazla 180 kelime, su basliklarla (kalin yazarak): "
    "**Ozet**, **Oran hareketi**, **Gecmis benzer maclar**, **Dikkat**. "
    "Acilis orani yoksa oran hareketi icin bunu belirt. Benzer mac sayisi 30'un altindaysa guvenin dusuk oldugunu soyle. "
    "Piyasanin ima ettigi olasiliklari ve benzer maclarin gerceklesme yuzdelerini karsilastir, fark varsa belirt."
)
SONUC_SAYIM = """
count(*) as n,
count(*) filter (where m.skor_ev > m.skor_dep) as ev,
count(*) filter (where m.skor_ev = m.skor_dep) as ber,
count(*) filter (where m.skor_ev < m.skor_dep) as dep,
count(*) filter (where m.skor_ev + m.skor_dep >= 3) as ust25,
count(*) filter (where m.skor_ev > 0 and m.skor_dep > 0) as kg_var,
round(avg(m.skor_ev + m.skor_dep)::numeric, 2) as gol_ort
"""


def olasilik(ms1, msx, ms2):
    """Oranlardan marji temizlenmis (normalize) ima edilen olasiliklar."""
    ters = [1 / float(ms1), 1 / float(msx), 1 / float(ms2)]
    toplam = sum(ters)
    return {
        "ev": round(100 * ters[0] / toplam, 1),
        "beraberlik": round(100 * ters[1] / toplam, 1),
        "deplasman": round(100 * ters[2] / toplam, 1),
        "marj_yuzde": round(100 * (toplam - 1), 1),
    }


def yuzdeler(r):
    n = r["n"] if r else 0
    if not n:
        return None

    def p(x):
        return round(100 * (x or 0) / n, 1)

    return {
        "mac_sayisi": n,
        "ev_yuzde": p(r["ev"]),
        "beraberlik_yuzde": p(r["ber"]),
        "deplasman_yuzde": p(r["dep"]),
        "ust25_yuzde": p(r["ust25"]),
        "kg_var_yuzde": p(r["kg_var"]),
        "gol_ortalamasi": float(r["gol_ort"]) if r["gol_ort"] is not None else None,
    }


def benzer_istatistik(c, mac_id, oran):
    """Arsivde kapanis MS oranlari benzer maclarin sonuc dagilimi (once %5, az ise %10 bant)."""
    try:
        ms1, msx, ms2 = float(oran["ms1"]), float(oran["msx"]), float(oran["ms2"])
    except (KeyError, TypeError, ValueError):
        return None

    def aralik(x, bant):
        d = max(0.06, x * bant)
        return [x - d, x + d]

    sonuc = None
    for bant in (0.05, 0.10):
        par = [mac_id] + aralik(ms1, bant) + aralik(msx, bant) + aralik(ms2, bant)
        r = c.execute(
            "select " + SONUC_SAYIM + " from odds_snapshots r "
            "join matches m on m.id = r.mac_id "
            "where r.asama = 'arsiv' and m.id <> %s "
            "and m.skor_ev is not null and m.skor_dep is not null "
            "and r.ms1 between %s and %s and r.msx between %s and %s "
            "and r.ms2 between %s and %s",
            par,
        ).fetchone()
        sonuc = yuzdeler(r)
        if sonuc:
            sonuc["oran_bandi_yuzde"] = int(round(bant * 100))
        if r and r["n"] >= 30:
            break
    return sonuc


def lig_tabani(c, lig_kodu, mac_id):
    if lig_kodu is None:
        return None
    r = c.execute(
        "select " + SONUC_SAYIM + " from matches m "
        "where m.lig_kodu = %s and m.id <> %s "
        "and m.skor_ev is not null and m.skor_dep is not null",
        [lig_kodu, mac_id],
    ).fetchone()
    return yuzdeler(r)


def hata_mesaji(e):
    """HTTPError govdesinden kisa hata metni (anahtar/sir icermez)."""
    try:
        v = json.loads(e.read().decode("utf-8"))
        m = (v.get("error") or {}).get("message") or v.get("message") or ""
    except Exception:
        m = ""
    return str(m)[:150]


def gemini_metin(baglam):
    anahtar = os.environ.get("GEMINI_API_KEY", "")
    if not anahtar:
        raise HTTPException(503, "GEMINI_API_KEY tanimli degil (Render ortam degiskeni)")
    model_adi = ANALIZ_MODEL.removeprefix("models/")
    govde = json.dumps({
        "system_instruction": {
            "parts": [{"text": ANALIZ_SISTEM}],
        },
        "contents": [{
            "role": "user",
            "parts": [{
                "text": "Mac verisi (JSON):\n" + json.dumps(baglam, ensure_ascii=False)
                        + "\n\nBu veriye dayanarak analizi yaz.",
            }],
        }],
        "generationConfig": {
            "maxOutputTokens": 900,
        },
    }).encode("utf-8")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model_adi, safe='')}:generateContent"
    )
    istek = urllib.request.Request(
        url,
        data=govde,
        headers={
            "x-goog-api-key": anahtar,
            "content-type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(istek, timeout=60) as yanit:
            veri = json.loads(yanit.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"yapay zeka hatasi {e.code}: {hata_mesaji(e)}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(504, "yapay zeka servisine ulasilamadi")
    adaylar = veri.get("candidates") or []
    parcalar = (((adaylar[0] if adaylar else {}).get("content") or {}).get("parts")) or []
    metin = "".join(p.get("text", "") for p in parcalar if isinstance(p.get("text"), str)).strip()
    if not metin:
        raise HTTPException(502, "yapay zeka bos yanit verdi")
    return metin


def oran_ozeti(d):
    return {z: d[z] for z in ANA_PAZAR if d and d.get(z) is not None}


@app.get("/mac/{mac_id}/analiz", dependencies=[Depends(yetki)])
def analiz(mac_id: int, yenile: bool = False):
    """Maci arsiv istatistikleriyle birlikte yapay zekaya yorumlatir."""
    with db() as c:
        r = c.execute(SECIM + " where m.id = %s", [mac_id]).fetchone()
        if not r:
            raise HTTPException(404, "mac bulunamadi")
        guncel = r["kapanis"] or r["acilis"]
        if not guncel or any(guncel.get(z) is None for z in ("ms1", "msx", "ms2")):
            raise HTTPException(422, "bu mac icin MS oranlari yok, analiz yapilamaz")
        anahtar = (
            mac_id,
            str((r["acilis"] or {}).get("alinma")),
            str((r["kapanis"] or {}).get("alinma")),
            ANALIZ_MODEL,
        )
        if not yenile and anahtar in ANALIZ_ONBELLEK:
            ANALIZ_ONBELLEK.move_to_end(anahtar)
            return dict(ANALIZ_ONBELLEK[anahtar], onbellek=True)
        ek = c.execute(EK, [mac_id]).fetchone() or {}
        benzer = benzer_istatistik(c, mac_id, guncel)
        taban = lig_tabani(c, r["lig_kodu"], mac_id)

    bugun = datetime.now(TR).date().isoformat()
    if ANALIZ_SAYAC["gun"] != bugun:
        ANALIZ_SAYAC["gun"], ANALIZ_SAYAC["adet"] = bugun, 0
    if ANALIZ_SAYAC["adet"] >= ANALIZ_LIMIT:
        raise HTTPException(429, f"gunluk analiz siniri doldu ({ANALIZ_LIMIT})")

    hareket = {
        z: v for z, v in (fark(r["acilis"], r["kapanis"]) or {}).items()
        if z in ANA_PAZAR and v
    }
    baglam = {
        "mac": {
            "lig": ek.get("lig_ad") or r["lig_kodu"],
            "ulke": ek.get("lig_ulke"),
            "tarih": tr(r["tarih"]),
            "ev": r["ev_ad"],
            "deplasman": r["dep_ad"],
        },
        "acilis_oranlari": oran_ozeti(r["acilis"]) or None,
        "guncel_oranlar": oran_ozeti(guncel),
        "guncel_oran_asamasi": "kapanis" if r["kapanis"] else "acilis",
        "oran_hareketi_kapanis_eksi_acilis": hareket or None,
        "ima_edilen_olasilik_yuzde": olasilik(guncel["ms1"], guncel["msx"], guncel["ms2"]),
        "benzer_maclar_arsiv": benzer,
        "lig_tabani_arsiv": taban,
    }
    metin = gemini_metin(baglam)
    ANALIZ_SAYAC["adet"] += 1
    sonuc = {"metin": metin, "model": ANALIZ_MODEL, "onbellek": False}
    ANALIZ_ONBELLEK[anahtar] = sonuc
    while len(ANALIZ_ONBELLEK) > 300:
        ANALIZ_ONBELLEK.popitem(last=False)
    return sonuc


# ---------------------------------------------------------------- bulten cekme paneli
GH_REPO = os.environ.get("GH_REPO", "") or "MuSa60-12/mac-takip"
GH_WORKFLOW = os.environ.get("GH_WORKFLOW", "") or "cekim.yml"
CEKIM_MODLARI = ("acilis", "kapanis", "sonuc")
SON_TETIK = {}


def gh_istek(yol, yontem="GET", govde=None):
    basliklar = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mac-takip-api",
    }
    token = os.environ.get("GH_TOKEN", "")
    if token:
        basliklar["Authorization"] = "Bearer " + token
    veri = None
    if govde is not None:
        veri = json.dumps(govde).encode("utf-8")
        basliklar["Content-Type"] = "application/json"
    istek = urllib.request.Request(
        "https://api.github.com" + yol, data=veri, headers=basliklar, method=yontem
    )
    with urllib.request.urlopen(istek, timeout=20) as yanit:
        ham = yanit.read()
        return yanit.status, (json.loads(ham.decode("utf-8")) if ham else None)


@app.get("/cekim/durum", dependencies=[Depends(yetki)])
def cekim_durum():
    out = {
        "depo": GH_REPO,
        "workflow": None,
        "calismalar": [],
        "tetikleme_hazir": bool(os.environ.get("GH_TOKEN")),
        "hata": None,
    }
    yol = f"/repos/{GH_REPO}/actions/workflows/{GH_WORKFLOW}"
    try:
        _, wf = gh_istek(yol)
        out["workflow"] = (wf or {}).get("state")
        _, rn = gh_istek(yol + "/runs?per_page=8")
        out["calismalar"] = [
            {
                "id": x.get("id"),
                "olay": x.get("event"),
                "durum": x.get("status"),
                "sonuc": x.get("conclusion"),
                "baslangic": x.get("run_started_at") or x.get("created_at"),
                "link": x.get("html_url"),
            }
            for x in (rn or {}).get("workflow_runs", [])
        ]
    except urllib.error.HTTPError as e:
        out["hata"] = f"GitHub {e.code}: {hata_mesaji(e)}"
    except (urllib.error.URLError, TimeoutError, OSError):
        out["hata"] = "GitHub'a ulasilamadi"
    return out


@app.post("/cekim/{mod}", dependencies=[Depends(yetki)])
def cekim_baslat(mod: str):
    """GitHub'daki cekim iş akışını elle tetikler (acilis, kapanis veya sonuc)."""
    if mod not in CEKIM_MODLARI:
        raise HTTPException(400, "mod: acilis, kapanis veya sonuc")
    if not os.environ.get("GH_TOKEN"):
        raise HTTPException(503, "GH_TOKEN tanimli degil (Render ortam degiskeni)")
    simdi = time.time()
    if simdi - SON_TETIK.get(mod, 0) < 60:
        raise HTTPException(429, "bu mod az once tetiklendi, 1 dakika bekle")
    try:
        gh_istek(
            f"/repos/{GH_REPO}/actions/workflows/{GH_WORKFLOW}/dispatches",
            "POST",
            {"ref": "main", "inputs": {"mod": mod}},
        )
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"GitHub {e.code}: {hata_mesaji(e)}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(504, "GitHub'a ulasilamadi")
    SON_TETIK[mod] = simdi
    return {"durum": "tetiklendi", "mod": mod}
```[cite: 4]

Değişiklikleri depona gönderdikten sonra Render'ın yeni dağıtımı bitirmesini bekleyip `/mac/{mac_id}/analiz` isteğiyle yanıtın geldiğini kontrol edebilirsin.
