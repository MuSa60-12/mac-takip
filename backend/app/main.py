"""mac-takip API v0.5.2: Neon'daki mac ve oranlari sunar, Storm (ucretsiz) ve Gemini analiz motorlari, bulten cekme tetigi."""
import http.cookiejar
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

try:
    from .evren import EVREN_SURUM, evren_analiz
    from .sizinti import SizintiHatasi, sizinti_temizle
    from .storm2 import AGIRLIK, FORM_ADET, H2H_ADET, MIN_H2H, h2h_ozeti, pazar_tahmini, takim_ozeti
except ImportError:
    from evren import EVREN_SURUM, evren_analiz
    from sizinti import SizintiHatasi, sizinti_temizle
    from storm2 import AGIRLIK, FORM_ADET, H2H_ADET, MIN_H2H, h2h_ozeti, pazar_tahmini, takim_ozeti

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


app = FastAPI(title="mac-takip api", version="0.5.2")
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
        try:
            if morebets_tazele(c, r):
                c.commit()
                r = c.execute(SECIM + " where m.id = %s", [mac_id]).fetchone()
        except Exception as e:
            c.rollback()
            print("morebets tazeleme hatasi:", type(e).__name__, str(e)[:200])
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


ANALIZ_MODEL = os.environ.get("ANALIZ_MODEL", "") or "gemini-3.5-flash-lite"
ANALIZ_LIMIT = _int_env("ANALIZ_GUNLUK_LIMIT", 60)  # gunde en fazla bu kadar yeni analiz
ANALIZ_ONBELLEK = OrderedDict()
ANALIZ_SAYAC = {"gun": None, "adet": 0}
ANA_PAZAR = [
    "ms1", "msx", "ms2", "cs1x", "cs12", "csx2",
    "au15_alt", "au15_ust", "au25_alt", "au25_ust", "au35_alt", "au35_ust",
    "kg_var", "kg_yok", "iy1", "iyx", "iy2", "iyau15_alt", "iyau15_ust",
]
STORM_SURUM = "Storm v2"
ANALIZ_SISTEM = (
    "Sen futbol oranlarını istatistiksel olarak yorumlayan bir analistsin. "
    "Yalnızca sana verilen sayılara dayan, sayı uydurma, verilmeyen bilgiyi (sakatlık, kadro, hava) bilmiyormuş gibi davran. "
    "Kesin sonuç tahmini verme, olasılık ve belirsizlik dili kullan, bahis tavsiyesi verme. "
    "Türkçe yaz, toplam en fazla 230 kelime, şu başlıklarla (kalın yazarak): "
    "**Özet**, **Oran hareketi**, **Geçmiş benzer maçlar**, **Form ve karşılaşmalar**, **Pazar özeti**, **Dikkat**. "
    "guncel_oran_asamasi 'acilis' ise kapanış oranı henüz yoktur: oran hareketi bölümünde 'henüz kapanış oranı yok' de, hareket yorumlama. "
    "Benzer maç sayısı 30'un altındaysa güvenin düşük olduğunu söyle. "
    "Piyasanın ima ettiği olasılıkları ve benzer maçların gerçekleşme yüzdelerini karşılaştır, fark varsa belirt. "
    "form_ev_arsiv, form_dep_arsiv ve h2h_arsiv alanlarını Form ve karşılaşmalar başlığında kısaca yorumla; alan boşsa 'veri yok' de. "
    "pazar_tahmini varsa Pazar özeti başlığında her pazar için en_muhtemel seçeneği ve olasılığını aynen aktar, "
    "kendi olasılık hesabını yapma, sayıları değiştirme; uyum 'düşük' ise sinyallerin ayrıştığını belirt."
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
        par = [mac_id, mac_id] + aralik(ms1, bant) + aralik(msx, bant) + aralik(ms2, bant)
        r = c.execute(
            "select " + SONUC_SAYIM + " from odds_snapshots r "
            "join matches m on m.id = r.mac_id "
            "where r.asama = 'arsiv' and m.id <> %s "
            "and m.tarih < coalesce((select tarih from matches where id = %s), 'infinity'::timestamptz) "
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
        "and m.tarih < coalesce((select tarih from matches where id = %s), 'infinity'::timestamptz) "
        "and m.skor_ev is not null and m.skor_dep is not null",
        [lig_kodu, mac_id, mac_id],
    ).fetchone()
    return yuzdeler(r)


def takim_satirlari(c, takim_id, mac_id, adet=FORM_ADET):
    """Takimin analiz edilen macin tarihinden ONCEKI son maclari (en yeniden eskiye).
    Henuz bitmemis olabilecek (son 3 saat) maclar sahte 0-0 riski nedeniyle alinmaz."""
    if takim_id is None:
        return []
    return c.execute(
        "select m.ev_id, m.dep_id, m.skor_ev, m.skor_dep, m.iy_ev, m.iy_dep from matches m "
        "where (m.ev_id = %s or m.dep_id = %s) and m.id <> %s "
        "and m.skor_ev is not null and m.skor_dep is not null "
        "and m.tarih < coalesce((select tarih from matches where id = %s), 'infinity'::timestamptz) "
        "and m.tarih < now() - interval '3 hours' "
        "order by m.tarih desc limit %s",
        [takim_id, takim_id, mac_id, mac_id, adet],
    ).fetchall()


def h2h_satirlari(c, ev_id, dep_id, mac_id, adet=H2H_ADET):
    """Iki takimin analiz edilen macin tarihinden ONCEKI karsilasmalari (iki yonlu)."""
    if ev_id is None or dep_id is None:
        return []
    return c.execute(
        "select m.ev_id, m.dep_id, m.skor_ev, m.skor_dep, m.iy_ev, m.iy_dep from matches m "
        "where ((m.ev_id = %s and m.dep_id = %s) or (m.ev_id = %s and m.dep_id = %s)) and m.id <> %s "
        "and m.skor_ev is not null and m.skor_dep is not null "
        "and m.tarih < coalesce((select tarih from matches where id = %s), 'infinity'::timestamptz) "
        "and m.tarih < now() - interval '3 hours' "
        "order by m.tarih desc limit %s",
        [ev_id, dep_id, dep_id, ev_id, mac_id, mac_id, adet],
    ).fetchall()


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


def tr_sayi(v, n=1):
    """Turkce ondalik virgul."""
    return f"{v:.{n}f}".replace(".", ",")


def ikili_yuzde(a, b):
    """Iki sonuclu pazarda (alt/ust, var/yok) marji temizlenmis ilk sonucun yuzdesi."""
    try:
        x, y = 1 / float(a), 1 / float(b)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return round(100 * x / (x + y), 1)


def guven_etiketi(n):
    return "düşük" if n < 30 else "orta" if n < 100 else "yüksek"


def sik_seyrek(fark):
    return "sık" if fark > 0 else "seyrek"


def storm_metin(b):
    """Baglamdaki sayilardan Turkce analiz metni uretir (sabit kurallar, ayni girdi = ayni cikti)."""
    mac, ima = b["mac"], b["ima_edilen_olasilik_yuzde"]
    guncel, acilis = b["guncel_oranlar"], b.get("acilis_oranlari")
    benzer, taban = b.get("benzer_maclar_arsiv"), b.get("lig_tabani_arsiv")
    ev, dep = mac["ev"], mac["deplasman"]
    adlar = {"ev": ev, "beraberlik": "Beraberlik", "deplasman": dep}
    bol = []

    # --- Özet
    en_iyi = max(("ev", "beraberlik", "deplasman"), key=lambda k: ima[k])
    f = ima[en_iyi]
    if en_iyi == "beraberlik" or f < 40:
        durum = "dengeli bir maç görünüyor"
    elif f >= 55:
        durum = f"{adlar[en_iyi]} belirgin favori"
    else:
        durum = f"{adlar[en_iyi]} hafif favori"
    ozet = [
        f"Piyasa (marj temizlenmiş): {ev} %{tr_sayi(ima['ev'])}, beraberlik %{tr_sayi(ima['beraberlik'])}, "
        f"{dep} %{tr_sayi(ima['deplasman'])} (marj %{tr_sayi(ima['marj_yuzde'])}); {durum}."
    ]
    ust_ima = ikili_yuzde(guncel.get("au25_ust"), guncel.get("au25_alt"))
    kg_ima = ikili_yuzde(guncel.get("kg_var"), guncel.get("kg_yok"))
    ek = []
    if ust_ima is not None:
        ek.append(f"2,5 üst %{tr_sayi(ust_ima)}")
    if kg_ima is not None:
        ek.append(f"KG var %{tr_sayi(kg_ima)}")
    if ek:
        ozet.append("Piyasanın ima ettiği: " + ", ".join(ek) + ".")
    if benzer and benzer["mac_sayisi"] >= 30:
        farklar = {
            "ev": benzer["ev_yuzde"] - ima["ev"],
            "beraberlik": benzer["beraberlik_yuzde"] - ima["beraberlik"],
            "deplasman": benzer["deplasman_yuzde"] - ima["deplasman"],
        }
        en_fark = max(farklar, key=lambda k: abs(farklar[k]))
        buyuk = abs(farklar[en_fark])
        uyum = "uyumlu" if buyuk <= 3 else "hafif ayrışıyor" if buyuk <= 6 else "belirgin ayrışıyor"
        ayrinti = "" if uyum == "uyumlu" else (
            f" ({adlar[en_fark]} geçmişte ima edilenden {tr_sayi(buyuk)} puan daha {sik_seyrek(farklar[en_fark])} gerçekleşmiş)"
        )
        ozet.append(f"Storm görüşü: piyasa ve geçmiş {uyum}{ayrinti}.")
    bol.append("**Özet**\n" + " ".join(ozet))

    # --- Oran hareketi
    hareket = []
    if b.get("guncel_oran_asamasi") != "kapanis":
        hareket.append("Henüz kapanış oranı yok, yalnızca açılış oranı var; hareket hesaplanamaz.")
    elif not acilis:
        hareket.append("Açılış oranı kayıtlı değil, hareket hesaplanamaz.")
    else:
        degisim = {}
        for z, ad in (("ms1", ev), ("msx", "Beraberlik"), ("ms2", dep)):
            x, y = acilis.get(z), guncel.get(z)
            if x and y:
                degisim[z] = (ad, x, y, 100 * (y - x) / x)
        if degisim:
            for ad, x, y, d in degisim.values():
                ok = "▼" if d < -0.4 else "▲" if d > 0.4 else "="
                hareket.append(f"{ad}: {tr_sayi(x, 2)} → {tr_sayi(y, 2)} ({ok} %{tr_sayi(d)})")
            z = min(degisim, key=lambda k: degisim[k][3])
            ad, _, _, d = degisim[z]
            if d <= -3:
                hareket.append(f"En belirgin hareket: {ad} oranı düştü, piyasa bu yöne kaydı.")
            elif max(v[3] for v in degisim.values()) < 3:
                hareket.append("Belirgin bir hareket yok.")
        else:
            hareket.append("Açılış ve kapanış MS oranları karşılaştırılamadı.")
    bol.append("**Oran hareketi**\n" + "\n".join(hareket))

    # --- Geçmiş benzer maçlar
    gecmis = []
    if benzer:
        gecmis.append(
            f"Arşivde MS oranları benzer (±%{benzer['oran_bandi_yuzde']}) {benzer['mac_sayisi']} maç: "
            f"{ev} %{tr_sayi(benzer['ev_yuzde'])}, beraberlik %{tr_sayi(benzer['beraberlik_yuzde'])}, "
            f"{dep} %{tr_sayi(benzer['deplasman_yuzde'])}; 2,5 üst %{tr_sayi(benzer['ust25_yuzde'])}, "
            f"KG var %{tr_sayi(benzer['kg_var_yuzde'])}"
            + (f", gol ort. {tr_sayi(benzer['gol_ortalamasi'], 2)}." if benzer.get("gol_ortalamasi") is not None else ".")
        )
        if ust_ima is not None:
            d = benzer["ust25_yuzde"] - ust_ima
            if abs(d) >= 5:
                gecmis.append(f"2,5 üst piyasanın ima ettiğinden {tr_sayi(abs(d))} puan daha {sik_seyrek(d)}.")
        if kg_ima is not None:
            d = benzer["kg_var_yuzde"] - kg_ima
            if abs(d) >= 5:
                gecmis.append(f"KG var piyasanın ima ettiğinden {tr_sayi(abs(d))} puan daha {sik_seyrek(d)}.")
    else:
        gecmis.append("Arşivde benzer oranlı maç bulunamadı.")
    if taban:
        gecmis.append(
            f"Lig tabanı ({mac['lig']}, {taban['mac_sayisi']} maç): ev %{tr_sayi(taban['ev_yuzde'])}, "
            f"beraberlik %{tr_sayi(taban['beraberlik_yuzde'])}, deplasman %{tr_sayi(taban['deplasman_yuzde'])}; "
            f"2,5 üst %{tr_sayi(taban['ust25_yuzde'])}, KG var %{tr_sayi(taban['kg_var_yuzde'])}."
        )
    bol.append("**Geçmiş benzer maçlar**\n" + "\n".join(gecmis))

    # --- Form ve karşılaşmalar
    fe, fd, h2h = b.get("form_ev_arsiv"), b.get("form_dep_arsiv"), b.get("h2h_arsiv")
    if fe or fd or h2h:
        fs = []
        for ad, f in ((ev, fe), (dep, fd)):
            if f:
                fs.append(
                    f"{ad} son {f['mac_sayisi']} maç: {f['galibiyet']}G {f['beraberlik']}B {f['maglubiyet']}M, "
                    f"maç başı {tr_sayi(f['atilan_ort'], 2)} attı, {tr_sayi(f['yenilen_ort'], 2)} yedi; "
                    f"2,5 üst %{tr_sayi(f['ust25_yuzde'])}, KG var %{tr_sayi(f['kg_var_yuzde'])}; son 5: {f['son5']}."
                )
            else:
                fs.append(f"{ad} için arşivde önceki maç bulunamadı.")
        if h2h:
            az = f" (örnek az, ağırlığı düşük)" if h2h["mac_sayisi"] < MIN_H2H else ""
            fs.append(
                f"Aralarındaki son {h2h['mac_sayisi']} maç{az}: {ev} {h2h['ev_galibiyet']} galibiyet, "
                f"{h2h['beraberlik']} beraberlik, {dep} {h2h['dep_galibiyet']} galibiyet; "
                f"maç başı {tr_sayi(h2h['gol_ortalamasi'], 2)} gol, 2,5 üst %{tr_sayi(h2h['ust25_yuzde'])}."
            )
        else:
            fs.append("Arşivde aralarında önceki karşılaşma yok.")
        bol.append("**Form ve karşılaşmalar**\n" + "\n".join(fs))

    # --- Pazar bazında en muhtemel sonuçlar
    pazarlar = b.get("pazar_tahmini") or []
    if pazarlar:
        ad_haritasi = {"piyasa": "piyasa", "benzer": "benzer maçlar", "form": "form", "h2h": "H2H"}
        satirlar = []
        for p in pazarlar:
            sinyal = ", ".join(f"{ad_haritasi.get(k, k)} %{tr_sayi(v)}" for k, v in p["sinyaller"].items())
            satirlar.append(
                f"{p['pazar']}: {p['en_muhtemel']} %{tr_sayi(p['olasilik'])} ({sinyal}); sinyal uyumu {p['uyum']}."
            )
        satirlar.append(
            "Olasılıklar sabit ağırlıklı bir karışımdır "
            f"(piyasa %{round(100 * AGIRLIK['piyasa'])}, benzer maçlar %{round(100 * AGIRLIK['benzer'])}, "
            f"form %{round(100 * AGIRLIK['form'])}, H2H %{round(100 * AGIRLIK['h2h'])}; eksik sinyalde yeniden dağıtılır)."
        )
        bol.append("**Pazar bazında en muhtemel sonuçlar**\n" + "\n".join(satirlar))

    # --- Dikkat
    n = benzer["mac_sayisi"] if benzer else 0
    dikkat = [f"Örneklem {n} maç, güven {guven_etiketi(n)}." if benzer else "Örneklem yok, güven düşük."]
    if fe or fd or h2h:
        dikkat.append("Kadro ve sakatlık bilgisi yok; bu istatistiksel bir özettir, kesin tahmin değildir.")
    else:
        dikkat.append("Kadro, sakatlık ve form bilgisi yok; bu istatistiksel bir özettir, kesin tahmin değildir.")
    bol.append("**Dikkat**\n" + " ".join(dikkat))
    return "\n\n".join(bol)


def oran_ozeti(d):
    return {z: d[z] for z in ANA_PAZAR if d and d.get(z) is not None}


@app.get("/mac/{mac_id}/analiz", dependencies=[Depends(yetki)])
def analiz(
    mac_id: int,
    yenile: bool = False,
    motor: str = Query("gemini", pattern="^(gemini|storm|evren)$"),
):
    """Maci arsiv istatistikleriyle yorumlar. motor=storm: ucretsiz kendi motorumuz,
    motor=gemini: Gemini yapay zeka yorumu (kota sinirli), motor=evren: coklu motor orkestrasyonu."""
    model_adi = (
        STORM_SURUM if motor == "storm"
        else EVREN_SURUM if motor == "evren"
        else ANALIZ_MODEL
    )
    with db() as c:
        r = c.execute(SECIM + " where m.id = %s", [mac_id]).fetchone()
        if not r:
            raise HTTPException(404, "mac bulunamadi")
        guncel = r["kapanis"] or r["acilis"]
        if not guncel or any(guncel.get(z) is None for z in ("ms1", "msx", "ms2")):
            raise HTTPException(422, "bu mac icin MS oranlari yok, analiz yapilamaz")
        anahtar = (
            mac_id,
            motor,
            str((r["acilis"] or {}).get("alinma")),
            str((r["kapanis"] or {}).get("alinma")),
            model_adi,
        )
        if not yenile and anahtar in ANALIZ_ONBELLEK:
            ANALIZ_ONBELLEK.move_to_end(anahtar)
            return dict(ANALIZ_ONBELLEK[anahtar], onbellek=True)
        ek = c.execute(EK, [mac_id]).fetchone() or {}
        benzer = benzer_istatistik(c, mac_id, guncel)
        taban = lig_tabani(c, r["lig_kodu"], mac_id)
        kimlik, form_ev_s, form_dep_s, h2h_s = {}, [], [], []
        try:
            kimlik = c.execute("select ev_id, dep_id from matches where id = %s", [mac_id]).fetchone() or {}
            form_ev_s = takim_satirlari(c, kimlik.get("ev_id"), mac_id)
            form_dep_s = takim_satirlari(c, kimlik.get("dep_id"), mac_id)
            h2h_s = h2h_satirlari(c, kimlik.get("ev_id"), kimlik.get("dep_id"), mac_id)
        except Exception as e:  # form/H2H alinamazsa analiz yine de calissin
            c.rollback()
            print("storm v2 form/h2h sorgu hatasi:", type(e).__name__, str(e)[:200])
            kimlik, form_ev_s, form_dep_s, h2h_s = {}, [], [], []

    kapanis_var = bool(r["kapanis"])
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
        "acilis_oranlari": (oran_ozeti(r["acilis"]) or None) if kapanis_var else None,
        "guncel_oranlar": oran_ozeti(guncel),
        "guncel_oran_asamasi": "kapanis" if kapanis_var else "acilis",
        "oran_hareketi_kapanis_eksi_acilis": hareket or None,
        "ima_edilen_olasilik_yuzde": olasilik(guncel["ms1"], guncel["msx"], guncel["ms2"]),
        "benzer_maclar_arsiv": benzer,
        "lig_tabani_arsiv": taban,
        "form_ev_arsiv": takim_ozeti(form_ev_s, kimlik.get("ev_id")),
        "form_dep_arsiv": takim_ozeti(form_dep_s, kimlik.get("dep_id")),
        "h2h_arsiv": h2h_ozeti(h2h_s, kimlik.get("ev_id")),
    }
    try:
        baglam["pazar_tahmini"] = pazar_tahmini(baglam)
    except Exception as e:
        print("storm v2 pazar_tahmini hatasi:", type(e).__name__, str(e)[:200])
        baglam["pazar_tahmini"] = []
    if not kapanis_var:
        baglam["not"] = "Kapanış oranı henüz yok; eldeki oranlar açılış oranlarıdır, oran hareketi hesaplanamaz."
    baglam, _ = sizinti_temizle(baglam)

    if motor == "storm":
        metin = storm_metin(baglam)
        sonuc = {"metin": metin, "model": model_adi, "motor": motor, "onbellek": False}
    elif motor == "evren":
        try:
            sonuc = evren_analiz(baglam, storm_metin)
        except SizintiHatasi as e:
            raise HTTPException(422, str(e))
    else:
        bugun = datetime.now(TR).date().isoformat()
        if ANALIZ_SAYAC["gun"] != bugun:
            ANALIZ_SAYAC["gun"], ANALIZ_SAYAC["adet"] = bugun, 0
        if ANALIZ_SAYAC["adet"] >= ANALIZ_LIMIT:
            raise HTTPException(429, f"günlük Gemini analiz sınırı doldu ({ANALIZ_LIMIT}); Storm'u dene")
        metin = gemini_metin(baglam)
        ANALIZ_SAYAC["adet"] += 1
        sonuc = {"metin": metin, "model": model_adi, "motor": motor, "onbellek": False}
    ANALIZ_ONBELLEK[anahtar] = sonuc
    while len(ANALIZ_ONBELLEK) > 300:
        ANALIZ_ONBELLEK.popitem(last=False)
    return sonuc


@app.get("/mac/{mac_id}/evren", dependencies=[Depends(yetki)])
def evren_uc(mac_id: int, yenile: bool = False):
    """EVREN coklu-motor (Storm + Gemini) analiz uc noktasi."""
    return analiz(mac_id=mac_id, yenile=yenile, motor="evren")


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


# ---------------------------------------------------------------- morebets erisim testi (gecici tani)
MB_BASE = "https://arsiv.mackolik.com"
MB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
SON_TANI = [0.0]

# --- mac detayi acilirken eksik Iy/Ms + detay pazarlari Mackolik morebets ucundan alma ---
# fetch.py / export_neon.py ile ayni kurallar: pazar_cikar'daki 26 pazar atlanir, GENIS'tekiler genis
# sutunlara (burada yalniz Iy/Ms), kalani match_detail.detay'a gider.
PAZAR_CIKAR = {44, 142, 143, 144, 145, 147, 148, 149, 150, 151, 152, 157, 203, 216, 218, 220,
               222, 224, 225, 226, 231, 299, 301, 331, 338, 340}
GENIS = {
    1: (None, {1: "ms1", 2: "msx", 3: "ms2"}),
    3: (None, {1: "cs1x", 2: "cs12", 3: "csx2"}),
    5: (None, {
        1: "iyms_11", 2: "iyms_1x", 3: "iyms_12",
        4: "iyms_x1", 5: "iyms_xx", 6: "iyms_x2",
        7: "iyms_21", 8: "iyms_2x", 9: "iyms_22",
    }),
    7: (None, {1: "iy1", 2: "iyx", 3: "iy2"}),
    11: (1.5, {1: "au15_alt", 2: "au15_ust"}),
    12: (2.5, {1: "au25_alt", 2: "au25_ust"}),
    13: (3.5, {1: "au35_alt", 2: "au35_ust"}),
    14: (1.5, {1: "iyau15_alt", 2: "iyau15_ust"}),
    38: (None, {1: "kg_var", 2: "kg_yok"}),
    43: (None, {1: "tga_01", 2: "tga_23", 3: "tga_45", 4: "tga_6p"}),
}
IYMS = ["iyms_11", "iyms_1x", "iyms_12", "iyms_x1", "iyms_xx", "iyms_x2",
        "iyms_21", "iyms_2x", "iyms_22"]
MB_BASLIK = {
    "User-Agent": MB_UA, "Accept": "*/*", "Accept-Language": "tr,en-US;q=0.9,en;q=0.8",
    "Referer": MB_BASE + "/Canli-Sonuclar", "X-Requested-With": "XMLHttpRequest",
}
SON_MB = {}        # mac id -> son deneme zamani (ayni maci 10 dk icinde tekrar cekme)
MB_ENGEL = [0.0]   # 403/429 gelirse bu zamana kadar Mackolik'e istek atma


def js_literal(raw):
    """JSON ise dogrudan okur; degilse JS nesne yazimini (tirnaksiz anahtar, tek tirnak) JSON'a cevirir."""
    raw = raw.strip()
    try:
        return json.loads(raw)
    except ValueError:
        pass
    out, i, n = [], 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch in "\"'":
            q, j, buf = ch, i + 1, []
            while j < n and raw[j] != q:
                if raw[j] == "\\" and j + 1 < n:
                    buf.append(raw[j:j + 2])
                    j += 2
                else:
                    buf.append(raw[j])
                    j += 1
            t = "".join(buf)
            if q == "'":
                t = t.replace('"', '\\"').replace("\\'", "'")
            out.append('"' + t + '"')
            i = j + 1
        elif ch.isalpha() or ch in "_$":
            j = i
            while j < n and (raw[j].isalnum() or raw[j] in "_$"):
                j += 1
            k = j
            while k < n and raw[k] in " \t\r\n":
                k += 1
            out.append('"' + raw[i:j] + '"' if k < n and raw[k] == ":" else raw[i:j])
            i = j
        else:
            out.append(ch)
            i += 1
    donusen = "".join(out)
    try:
        return json.loads(donusen)
    except ValueError as e:
        p = getattr(e, "pos", 0) or 0
        raise ValueError(f"{getattr(e, 'msg', e)} @{p}: {donusen[max(0, p - 50):p + 50]!r}")


def mb_odd(x):
    """Sitenin kurali: Odd 1 veya altindaysa '-' (oran yok)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 1.0 else None


def tam_sayi(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def morebets_ayir(metin):
    """-> (iyms {sutun: oran}, detay {tip: {sov: [oranlar]}}, pazar_sayisi). export_neon.py ile ayni biçim."""
    try:
        veri = js_literal(metin)
        pazarlar = (veri.get("Event") or {}).get("Markets") or []
    except Exception as e:
        raise ValueError(f"ayrisamadi ({type(e).__name__}): {str(e)[:200]}")
    iyms, detay = {}, {}
    for m in pazarlar:
        tip = tam_sayi((m.get("MarketType") or {}).get("Id"))
        if tip is None or tip in PAZAR_CIKAR:
            continue
        try:
            sov = float(m.get("SOV")) if m.get("SOV") is not None else 0.0
        except (TypeError, ValueError):
            sov = 0.0
        for o in m.get("Outcomes") or []:
            no, odd = tam_sayi(o.get("OutcomeNo")), mb_odd(o.get("Odd"))
            if no is None or no < 1 or odd is None:
                continue
            g = GENIS.get(tip)
            if g is not None:
                bek, harita = g
                if no in harita and (bek is None or abs(sov - bek) < 1e-9):
                    if tip == 5:
                        iyms[harita[no]] = odd
                    continue
            lst = detay.setdefault(str(tip), {}).setdefault(f"{sov:g}", [])
            while len(lst) < no:
                lst.append(None)
            lst[no - 1] = round(odd, 2)
    return iyms, detay, len(pazarlar)


def morebets_getir(mac_no):
    url = f"{MB_BASE}/AjaxHandlers/IddaaHandler.aspx?command=morebets&mac={int(mac_no)}&type=1"
    with urllib.request.urlopen(urllib.request.Request(url, headers=MB_BASLIK), timeout=15) as y:
        return y.read().decode("utf-8", "replace")


def _sql_iyms(asama):
    # acilis: ilk gorulen deger korunur; kapanis: yeni deger yazilir (bos gelirse eskisi kalir)
    kalip = "{c} = coalesce({c}, %({c})s::numeric)" if asama == "acilis" else "{c} = coalesce(%({c})s::numeric, {c})"
    return ("update odds_snapshots set " + ", ".join(kalip.format(c=c) for c in IYMS)
            + " where mac_id = %(id)s and asama = %(asama)s")


SQL_IYMS = {"acilis": _sql_iyms("acilis"), "kapanis": _sql_iyms("kapanis")}
SQL_DETAY = ("insert into match_detail (mac_id, detay) values (%s, %s::jsonb) "
             "on conflict (mac_id) do update set detay = excluded.detay")
SQL_DETAY_ISARET = ("insert into match_detail (mac_id, detay) values (%s, '{}'::jsonb) "
                    "on conflict (mac_id) do nothing")


def morebets_tazele(c, r):
    """Arsiv kaydi olmayan (bot) macta Iy/Ms veya detay eksikse Mackolik'ten ceker, Neon'a yazar.
    Degisiklik yapildiysa True doner. Hata olursa cagiran yakalar."""
    if os.environ.get("MOREBETS_API") == "0":
        return False
    mac_id = r["id"]
    simdi = time.time()
    if simdi < MB_ENGEL[0] or simdi - SON_MB.get(mac_id, 0) < 600:
        return False
    var = {x["asama"]: x["iyms"] for x in c.execute(
        "select asama, iyms_11 is not null as iyms from odds_snapshots where mac_id = %s", [mac_id]).fetchall()}
    if not var or "arsiv" in var:
        return False
    d = c.execute("select detay from match_detail where mac_id = %s", [mac_id]).fetchone()
    kapanis_eksik = "kapanis" in var and not var["kapanis"]
    if d is not None and not kapanis_eksik:
        return False
    SON_MB[mac_id] = simdi
    try:
        metin = morebets_getir(mac_id)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            MB_ENGEL[0] = simdi + 900
        return False
    except (urllib.error.URLError, TimeoutError, OSError):
        return False
    iyms, detay = ({}, {}) if not metin.strip() else morebets_ayir(metin)[:2]
    if ozet(r)["bitti"]:
        hedef = ["kapanis"] if "kapanis" in var else ["acilis"]
    else:
        hedef = [a for a in ("acilis", "kapanis") if a in var]
    if iyms:
        for a in hedef:
            p = {col: iyms.get(col) for col in IYMS}
            p.update(id=mac_id, asama=a)
            c.execute(SQL_IYMS[a], p)
    if detay:
        c.execute(SQL_DETAY, [mac_id, json.dumps(detay, separators=(",", ":"), ensure_ascii=False)])
    elif d is None:
        c.execute(SQL_DETAY_ISARET, [mac_id])
    return bool(iyms or detay or d is None)


def mb_dene(ad, mac_no, url, opener, basliklar):
    istek = urllib.request.Request(url, headers=basliklar)
    try:
        with opener.open(istek, timeout=20) as y:
            ham, kod = y.read(), y.status
    except urllib.error.HTTPError as e:
        ham, kod = (e.read() or b""), e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"deneme": ad, "mac": mac_no, "kod": None, "hata": type(e).__name__}
    metin = ham.decode("utf-8", "replace")
    out = {"deneme": ad, "mac": mac_no, "kod": kod, "bayt": len(ham),
           "ornek": " ".join(metin.split())[:80]}
    if kod == 200 and "IddaaHandler" in url:
        try:
            iyms, detay, npaz = morebets_ayir(metin)
            out["ornek"] = f"AYRISTI: {npaz} pazar, {len(iyms)} iyms, {len(detay)} detay tipi"
        except ValueError as e:
            out["ornek"] = "AYRISMA HATASI: " + str(e)[:220]
    return out


@app.get("/tani/morebets", dependencies=[Depends(yetki)])
def tani_morebets():
    """Render sunucusundan Mackolik morebets ucune erisilip erisilemedigini dener (yalnizca tani, veri yazmaz)."""
    simdi = time.time()
    if simdi - SON_TANI[0] < 30:
        raise HTTPException(429, "30 saniye bekle")
    SON_TANI[0] = simdi
    with db() as c:
        r = c.execute(
            "select m.id from matches m join odds_snapshots a on a.mac_id = m.id and a.asama = 'acilis' "
            "where m.tarih > now() order by m.tarih limit 1"
        ).fetchone()
    maclar = ([r["id"]] if r else []) + [3272603]
    basliklar = {
        "User-Agent": MB_UA, "Accept": "*/*", "Accept-Language": "tr,en-US;q=0.9,en;q=0.8",
        "Referer": MB_BASE + "/Canli-Sonuclar", "X-Requested-With": "XMLHttpRequest",
    }
    sonuc = []
    for mac_no in maclar:
        url = f"{MB_BASE}/AjaxHandlers/IddaaHandler.aspx?command=morebets&mac={int(mac_no)}&type=1"
        sonuc.append(mb_dene("duz", mac_no, url, urllib.request.build_opener(), basliklar))
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        sonuc.append(mb_dene("sayfa", mac_no, MB_BASE + "/Genis-Iddaa-Programi", op, {"User-Agent": MB_UA}))
        sonuc.append(mb_dene("oturumlu", mac_no, url, op, basliklar))
    return {"sonuc": sonuc}
