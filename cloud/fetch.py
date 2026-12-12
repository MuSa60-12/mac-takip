"""Bulut cekim: Mackolik program ucu -> Neon.
Kullanim: python cloud/fetch.py acilis|kapanis|sonuc"""
import json
import os
import re
import sys
import time
from collections import Counter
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

BITIS_DK = 120  # baslangictan bu kadar dk sonra mac bitmis sayilir, skor ancak o zaman yazilir
BASLIK = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "tr,en-US;q=0.9,en;q=0.8",
}
sc = None
hazir = False
IZIN = None  # izinli_ligler tablosundaki lig kodlari; None ise filtre yok
ATLANAN = 0
ATLANAN_LIG = {}  # lig_kodu -> {mac_id: 'ev - dep'}; hangi liglerin eleniyor oldugunu gostermek icin


def kur():
    global sc, hazir
    sc = cloudscraper.create_scraper()
    sc.headers.update(BASLIK)
    hazir = False


kur()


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


def program_cek(gun_param, np, deneme=3, sort_dir=-1):
    """Program ucunu ister; 403/gecici hatada yeni oturumla yeniden dener."""
    for d in range(deneme):
        try:
            oturum()
            r = sc.get(
                BASE + "/AjaxHandlers/ProgramDataHandler.ashx",
                params={"type": 6, "sortValue": "DATE", "day": gun_param,
                        "sort": -1, "sortDir": sort_dir, "groupId": -1, "np": np, "sport": 1},
                headers={"Referer": BASE + "/Genis-Iddaa-Programi",
                         "X-Requested-With": "XMLHttpRequest"},
                timeout=20)
            r.raise_for_status()
            return js(r.text)
        except Exception as e:
            if d == deneme - 1:
                raise
            print(f"yeniden deneniyor ({d + 1}/{deneme - 1}) {gun_param}: {e}")
            time.sleep(3 * (d + 1))
            kur()


def satirlar(veri):
    global ATLANAN
    sinir = datetime.now(TR) - timedelta(minutes=BITIS_DK)
    out = []
    for g in veri.get("m", []):
        for m in g.get("m", []):
            try:
                tarih = m[7] or g.get("d")
                t = datetime.strptime(f"{tarih} {m[6]}", "%d.%m.%Y %H:%M").replace(tzinfo=TR)
                biten = t <= sinir  # baslamamis macin 0-0'i skor sayilmaz
                k = {"id": int(m[0]), "tarih": t, "ev_ad": m[1], "dep_ad": m[3],
                     "skor_ev": tam(m[8]) if biten else None,
                     "skor_dep": tam(m[9]) if biten else None,
                     "lig_kodu": str(m[26])}
                for ad, i in ORAN.items():
                    k[ad] = sayi(m[i])
                if IZIN is not None and k["lig_kodu"] not in IZIN:
                    ATLANAN += 1
                    ATLANAN_LIG.setdefault(k["lig_kodu"], {})[k["id"]] = f'{k["ev_ad"]} - {k["dep_ad"]}'
                    continue
                out.append(k)
            except (IndexError, TypeError, ValueError):
                continue
    return out


TOPLU = None


def toplu():
    """Gunsuz toplu uc: son gunler + gelecek gunler tek istekte gelir. Bir calismada bir kez cekilir."""
    global TOPLU
    if TOPLU is None:
        TOPLU = satirlar(program_cek("-1", 0, 3, 1))
        gunler = Counter(k["tarih"].date() for k in TOPLU)
        print("toplu uc:", len(TOPLU), "mac;", ", ".join(f"{g:%d.%m} {n}" for g, n in sorted(gunler.items())))
    return TOPLU


def toplu_sec(gun):
    bas = datetime.combine(gun, datetime.min.time(), tzinfo=TR)
    son = bas + timedelta(days=1, hours=6)  # gece yarisindan sonraki maclar onceki gunun programinda
    sec = [k for k in toplu() if bas <= k["tarih"] < son]
    oranli = sum(1 for k in sec if k["ms1"] is not None)
    print(f"toplu uctan {gun}: {len(sec)} secildi, {oranli} oranli")
    return sec


# (sortDir, np) biçimleri: Mackolik bazı biçimlere gün bazında 403 veriyor; gözlenen çalışanlar önce.
KOMBINLER = [(1, 0), (-1, 1), (-1, 0), (1, 1)]


def gun_cek(gun):
    bugun = datetime.now(TR).date()
    gp = gun.strftime("%d.%m.%Y")
    if gun <= bugun + timedelta(days=4):
        son = None
        for sd, npv in KOMBINLER:
            try:
                kay = satirlar(program_cek(gp, npv, 1, sd))
                print(f"{gun}: gunluk uc (sortDir={sd}, np={npv}) {len(kay)} mac")
                return kay
            except Exception as e:
                son = e
        print("HATA", gun, "tum bicimler basarisiz:", str(son)[:70], "-> toplu uca geciliyor")
    # Programin yayinlanmadigi uzak gunler ve gunluk uclarin hepsi 403 verirse toplu uctan secilir.
    return toplu_sec(gun)


def baglan():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=30)


def izinli_ligler():
    """izinli_ligler tablosundaki kodlar. Yeni lig eklemek icin o tabloya satir ekle.
    Tablo yok/bos ise ya da LIG_FILTRE=0 ise None doner (filtre uygulanmaz)."""
    if os.environ.get("LIG_FILTRE") == "0":
        return None
    try:
        with baglan() as c, c.cursor() as cur:
            cur.execute("select lig_kodu from izinli_ligler")
            kodlar = {r[0] for r in cur.fetchall()}
    except Exception as e:
        print("izinli_ligler okunamadi, filtre uygulanmiyor:", e)
        return None
    return kodlar or None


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
    gun_sayisi = 6  # dun .. bugun+4: program en fazla ~3 gun sonrasini gosterir, daha uzaktaki tekil satirlar alinmaz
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
    gunler = {alt.date(), ust.date()}
    if alt.hour < 8:  # dunun programi yalnizca gece pencerelerinde gerekir (toplu uc agir)
        gunler.add(alt.date() - timedelta(days=1))
    gunler = sorted(gunler)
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


def teshis():
    """Sayfanin gun secimini nasil yaptigini log'a yazar (veritabani kullanmaz)."""
    from urllib.parse import urljoin
    sayfa = BASE + "/Genis-Iddaa-Programi"
    oturum()
    r = sc.get(sayfa, timeout=20)
    html = r.text
    print("sayfa:", r.status_code, len(html), "bayt")
    print("gun secenekleri:", re.findall(r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>\s*([^<]{0,30})', html)[:14])
    srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html)
    print("scriptler:", srcs)
    anahtar = re.compile(r"ProgramDataHandler|[?&]day=|[\"']day[\"']\s*:|selectedDay|changeDay|getDay", re.I)

    def tara(ad, metin):
        n = 0
        for m in anahtar.finditer(metin):
            n += 1
            if n > 12:
                break
            parca = metin[max(0, m.start() - 160): m.end() + 200].replace("\n", " ").replace("\r", " ")
            print(f"[{ad}#{n}]", " ".join(parca.split()))
        print(f"[{ad}] eslesme:", n)

    tara("html", html)
    for u in srcs:
        tam_url = urljoin(sayfa, u)
        if "mackolik" not in tam_url:
            continue
        try:
            js_metin = sc.get(tam_url, timeout=20).text
        except Exception as e:
            print("script alinamadi", tam_url, e)
            continue
        tara(tam_url.split("/")[-1][:40], js_metin)


def deneme():
    """Farkli istek bicimlerini dener, hangisinin 200 verdigini ve hangi gunlerin geldigini yazar."""
    oturum()
    bugun = datetime.now(TR).date()

    def gp(n):
        return (bugun + timedelta(days=n)).strftime("%d.%m.%Y")

    basliklar = {"Referer": BASE + "/Genis-Iddaa-Programi", "X-Requested-With": "XMLHttpRequest"}
    secenekler = [
        ("kontrol bugun sd-1 np1", gp(0), -1, 1),
        ("bugun sd1 np1", gp(0), 1, 1),
        ("yarin sd1 np1", gp(1), 1, 1),
        ("yarin sd1 np0", gp(1), 1, 0),
        ("yarin sd-1 np0", gp(1), -1, 0),
        ("dun sd1 np0", gp(-1), 1, 0),
        ("+3 gun sd1 np1", gp(3), 1, 1),
        ("ofset 1 sd1 np1", "1", 1, 1),
        ("toplu -1 sd1 np1", "-1", 1, 1),
        ("toplu -1 sd1 np0", "-1", 1, 0),
    ]
    for ad, gun, sd, npv in secenekler:
        try:
            r = sc.get(BASE + "/AjaxHandlers/ProgramDataHandler.ashx",
                       params={"type": 6, "sortValue": "DATE", "day": gun, "sort": -1,
                               "sortDir": sd, "groupId": -1, "np": npv, "sport": 1},
                       headers=basliklar, timeout=20)
            if r.ok:
                kay = satirlar(js(r.text))
                gunler = Counter(k["tarih"].date() for k in kay)
                print(f"{ad} (day={gun}) -> {r.status_code}, {len(kay)} mac;",
                      ", ".join(f"{g:%d.%m} {n}" for g, n in sorted(gunler.items())))
            else:
                print(f"{ad} (day={gun}) -> {r.status_code}")
        except Exception as e:
            print(f"{ad} (day={gun}) -> hata", str(e)[:90])
        time.sleep(1)
    try:
        r = sc.get(BASE + "/AjaxHandlers/ProgramComboHandler.ashx",
                   params={"sport": 1, "type": 6, "sortValue": "DATE", "week": "", "day": "-1",
                           "sortDir": 1, "groupId": -1, "np": 1},
                   headers=basliklar, timeout=20)
        print("combo:", r.status_code, " ".join(r.text.split())[:900])
    except Exception as e:
        print("combo hata", str(e)[:90])


def sayim():
    """Ham yanittaki gun basligi sayilarini, ayristirilamayan ve basliktan farkli tarihli satirlari yazar."""
    oturum()
    bugun = datetime.now(TR).date()

    def gp(n):
        return (bugun + timedelta(days=n)).strftime("%d.%m.%Y")

    def sirala(d):
        try:
            g, a_, y = str(d).split(".")
            return (int(y), int(a_), int(g))
        except Exception:
            return (0, 0, 0)

    istekler = [("toplu", "-1", 0, 1), ("bugun", gp(0), 1, -1), ("yarin", gp(1), 0, 1)]
    for ad, gun, npv, sd in istekler:
        try:
            veri = program_cek(gun, npv, 3, sd)
        except Exception as e:
            print(f"== {ad}: istek basarisiz", str(e)[:70])
            continue
        ham, ayri, dusen, ornek, idler, saat = Counter(), Counter(), Counter(), [], [], {}
        for g in veri.get("m", []):
            d = g.get("d")
            for m in g.get("m", []):
                ham[d] += 1
                saat.setdefault(d, []).append(str(m[6]))
                try:
                    idler.append(int(m[0]))
                    tarih = m[7] or d
                    datetime.strptime(f"{tarih} {m[6]}", "%d.%m.%Y %H:%M")
                    if m[7] and m[7] != d:
                        ayri[(d, m[7])] += 1
                        if len(ornek) < 6:
                            ornek.append((m[0], m[1], m[3], m[6], m[7], d))
                except Exception as e:
                    dusen[type(e).__name__] += 1
                    if len(ornek) < 6:
                        ornek.append(("HATA", str(m)[:110]))
        print(f"== {ad} (day={gun}, np={npv}, sortDir={sd}): {sum(ham.values())} ham satir, {len(set(idler))} benzersiz id")
        print("ham baslik sayilari:", ", ".join(f"{k} {v}" for k, v in sorted(ham.items(), key=lambda x: sirala(x[0]))))
        print("saat araligi:", ", ".join(f"{k} {min(v)}-{max(v)}" for k, v in sorted(saat.items(), key=lambda x: sirala(x[0]))))
        print("m[7] baslikla farkli:", dict(ayri) or "yok")
        print("ayristirilamayan:", dict(dusen) or "yok")
        for o in ornek:
            print("  ornek:", o)
        time.sleep(1)


MODLAR = {"acilis": acilis, "kapanis": kapanis, "sonuc": sonuc, "teshis": teshis, "deneme": deneme, "sayim": sayim}

if __name__ == "__main__":
    mod = sys.argv[1] if len(sys.argv) > 1 else "kapanis"
    if mod not in MODLAR:
        sys.exit("mod: acilis, kapanis, sonuc, teshis, deneme veya sayim")
    IZIN = izinli_ligler() if mod not in ("teshis", "deneme", "sayim") else None
    print("izinli lig:", "filtre yok" if IZIN is None else len(IZIN))
    MODLAR[mod]()
    print("lig filtresiyle atlanan:", ATLANAN)
    for kod, v in sorted(ATLANAN_LIG.items(), key=lambda x: -len(x[1]))[:12]:
        print(f"  atlanan lig {kod}: {len(v)} mac, ornek: {next(iter(v.values()))}")
