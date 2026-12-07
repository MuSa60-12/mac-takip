"""Bulut cekim: Mackolik program ucu -> Neon.
Kullanim: python cloud/fetch.py acilis|kapanis|sonuc"""
import json
import os
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import cloudscraper
import psycopg

TR = ZoneInfo("Europe/Istanbul")
BASE = "https://arsiv.mackolik.com"
ORAN = {
    "ms1": 16, "msx": 17, "ms2": 18,
    "cs1x": 19, "cs12": 20, "csx2": 21,
    "au25_alt": 22, "au25_ust": 23,
    "tga_01": 29, "tga_23": 30, "tga_45": 31, "tga_6p": 32,
    "iy1": 33, "iyx": 34, "iy2": 35,
    "kg_var": 39, "kg_yok": 40,
    "iyau15_alt": 42, "iyau15_ust": 43,
    "au15_alt": 44, "au15_ust": 45,
    "au35_alt": 46, "au35_ust": 47,
}
ODDS = list(ORAN)

sc = cloudscraper.create_scraper()
sc.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "tr,en-US;q=0.9,en;q=0.8",
})
hazir = False


def oturum():
    global hazir
    if not hazir:
        sc.get(BASE + "/Genis-Iddaa-Programi", timeout=20)
        hazir = True


def js(raw):
    s = re.sub(r'([{,])(\w+):', r'\1"\2":', raw)
    return json.loads(s.replace("'", '"'))


def sayi(x):
    try:
        v = float(str(x).replace(",", "."))
    except ValueError:
        return None
    return v if v > 0 else None


def tam(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def gun_cek(gun):
    oturum()
    r = sc.get(
        BASE + "/AjaxHandlers/ProgramDataHandler.ashx",
        params={"type": 6, "sortValue": "DATE", "day": gun.strftime("%d.%m.%Y"),
                "sort": -1, "sortDir": -1, "groupId": -1, "np": 1, "sport": 1},
        headers={"Referer": BASE + "/Genis-Iddaa-Programi",
                 "X-Requested-With": "XMLHttpRequest"},
        timeout=20)
    r.raise_for_status()
    out = []
    for g in js(r.text).get("m", []):
        for m in g.get("m", []):
            try:
                tarih = m[7] or g.get("d")
                t = datetime.strptime(f"{tarih} {m[6]}", "%d.%m.%Y %H:%M").replace(tzinfo=TR)
                k = {"id": int(m[0]), "tarih": t, "ev_ad": m[1], "dep_ad": m[3],
                     "skor_ev": tam(m[8]), "skor_dep": tam(m[9]), "lig_kodu": str(m[26])}
                for ad, i in ORAN.items():
                    k[ad] = sayi(m[i])
                out.append(k)
            except (IndexError, TypeError, ValueError):
                continue
    return out


def baglan():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=30)


def maclari_yaz(cur, kay):
    cur.executemany(
        """insert into matches (id, tarih, ev_ad, dep_ad, skor_ev, skor_dep, lig_kodu)
           values (%(id)s, %(tarih)s, %(ev_ad)s, %(dep_ad)s, %(skor_ev)s, %(skor_dep)s, %(lig_kodu)s)
           on conflict (id) do update set tarih = excluded.tarih,
             ev_ad = excluded.ev_ad, dep_ad = excluded.dep_ad,
             skor_ev = coalesce(excluded.skor_ev, matches.skor_ev),
             skor_dep = coalesce(excluded.skor_dep, matches.skor_dep),
             lig_kodu = excluded.lig_kodu, guncelleme = now()""", kay)


def oran_yaz(cur, kay, asama):
    kolon = ", ".join(ODDS)
    yer = ", ".join(f"%({a})s" for a in ODDS)
    if asama == "acilis":
        son = "on conflict (mac_id, asama) do nothing"
    else:
        guncel = ", ".join(f"{a} = excluded.{a}" for a in ODDS)
        son = f"on conflict (mac_id, asama) do update set {guncel}, alinma = now()"
    cur.executemany(
        f"insert into odds_snapshots (mac_id, asama, {kolon}) "
        f"values (%(id)s, '{asama}', {yer}) {son}", kay)


def tekil(kay):
    """Ayni mac iki gunun programinda gorunurse tek kayit birakir."""
    return list({k["id"]: k for k in kay}.values())


def acilis():
    bugun = datetime.now(TR).date()
    gun_sayisi = 8
    hata = 0
    with baglan() as c, c.cursor() as cur:
        # Dun de taranir: Mackolik gece yarisindan sonraki maclari onceki gunun programinda verir.
        for i in range(-1, gun_sayisi - 1):
            gun = bugun + timedelta(days=i)
            try:
                kay = gun_cek(gun)
            except Exception as e:
                hata += 1
                print("HATA", gun, e)
                continue
            kay = tekil(kay)
            maclari_yaz(cur, kay)
            simdi = datetime.now(TR)
            oranli = [k for k in kay if k["ms1"] is not None and k["tarih"] > simdi]
            oran_yaz(cur, oranli, "acilis")
            c.commit()
            print(gun, len(kay), "mac,", len(oranli), "oranli")
    if hata == gun_sayisi:
        sys.exit(1)


def kapanis(min_dk=1, max_dk=16):
    simdi = datetime.now(TR)
    alt = simdi + timedelta(minutes=min_dk)
    ust = simdi + timedelta(minutes=max_dk)
    # Gece yarisindan sonraki maclar bir onceki gunun programinda listelenir,
    # bu yuzden pencerenin gunu, bir onceki gun ve (gece yarisi gecilirse) ertesi gun taranir.
    gunler = sorted({alt.date() - timedelta(days=1), alt.date(), ust.date()})
    kay, hata = [], 0
    for gun in gunler:
        try:
            kay += gun_cek(gun)
        except Exception as e:
            hata += 1
            print("HATA", gun, e)
    if hata == len(gunler):
        sys.exit(1)
    hedef = tekil([k for k in kay if k["ms1"] is not None and alt <= k["tarih"] < ust])
    if not hedef:
        print("Kapanis penceresinde mac yok (veritabanina baglanilmadi)")
        return
    with baglan() as c, c.cursor() as cur:
        maclari_yaz(cur, hedef)
        oran_yaz(cur, hedef, "kapanis")
        c.commit()
    print(len(hedef), "macin kapanisi yazildi")


def sonuc():
    bugun = datetime.now(TR).date()
    kay = []
    for i in (-1, 0):
        gun = bugun + timedelta(days=i)
        try:
            kay += [k for k in gun_cek(gun)
                    if k["skor_ev"] is not None and k["skor_dep"] is not None]
        except Exception as e:
            print("HATA", gun, e)
    if not kay:
        print("Skorlu mac yok (veritabanina baglanilmadi)")
        return
    kay = tekil(kay)
    with baglan() as c, c.cursor() as cur:
        cur.executemany(
            "update matches set skor_ev = %(skor_ev)s, skor_dep = %(skor_dep)s, "
            "guncelleme = now() where id = %(id)s and "
            "(skor_ev is distinct from %(skor_ev)s or skor_dep is distinct from %(skor_dep)s)",
            kay)
        c.commit()
    print(len(kay), "skorlu mac goruldu, degisenler guncellendi")


MODLAR = {"acilis": acilis, "kapanis": kapanis, "sonuc": sonuc}

if __name__ == "__main__":
    mod = sys.argv[1] if len(sys.argv) > 1 else "kapanis"
    if mod not in MODLAR:
        sys.exit("mod: acilis, kapanis veya sonuc")
    MODLAR[mod]()
