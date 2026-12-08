"""Probe: gecmis gun neden 403 veriyor? Veritabanina dokunmaz.
Kullanim: python cloud/cloud/probe.py"""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import cloudscraper

TR = ZoneInfo("Europe/Istanbul")
BASE = "https://arsiv.mackolik.com"
URL = BASE + "/AjaxHandlers/ProgramDataHandler.ashx"
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "tr,en-US;q=0.9,en;q=0.8",
}
HDR = {"Referer": BASE + "/Genis-Iddaa-Programi", "X-Requested-With": "XMLHttpRequest"}


def oturum():
    sc = cloudscraper.create_scraper()
    sc.headers.update(UA)
    sc.get(BASE + "/Genis-Iddaa-Programi", timeout=20)
    return sc


def js(raw):
    s = re.sub(r'([{,])(\w+):', r'\1"\2":', raw)
    return json.loads(s.replace("'", '"'))


def dene(ad, sc, day, np=1, sort_dir=-1, headers=HDR):
    p = {"type": 6, "sortValue": "DATE", "day": day, "sort": -1,
         "sortDir": sort_dir, "groupId": -1, "np": np, "sport": 1}
    try:
        r = sc.get(URL, params=p, headers=headers, timeout=20)
    except Exception as e:
        print(f"{ad}: ISTEK HATASI {e}")
        return None
    print(f"{ad}: {r.status_code}, {len(r.text)} bayt")
    return r if r.status_code == 200 else None


def say(r):
    """Program icinde gece 00:00-06:00 maclarini sayar."""
    try:
        v = js(r.text)
    except Exception as e:
        print("   ayristirilamadi:", e)
        return
    toplam, gece, tarihler = 0, 0, {}
    for g in v.get("m", []):
        for m in g.get("m", []):
            toplam += 1
            try:
                t = datetime.strptime(f"{m[7] or g.get('d')} {m[6]}", "%d.%m.%Y %H:%M")
            except Exception:
                continue
            tarihler[t.date().isoformat()] = tarihler.get(t.date().isoformat(), 0) + 1
            if t.hour < 6:
                gece += 1
    print(f"   toplam {toplam} mac, 00-06 arasi {gece}, gunlere gore {tarihler}")


def main():
    bugun = datetime.now(TR).date()
    f = lambda d: (bugun + timedelta(days=d)).strftime("%d.%m.%Y")
    sc = oturum()
    r = dene("1 bugun np=1", sc, f(0)); r and say(r)
    r = dene("2 yarin np=1", sc, f(1)); r and say(r)
    r = dene("3 dun np=1", sc, f(-1)); r and say(r)
    r = dene("4 dun np=0", sc, f(-1), np=0); r and say(r)
    r = dene("5 dun sortDir=1", sc, f(-1), sort_dir=1); r and say(r)
    r = dene("6 dun XHR basligi yok", sc, f(-1), headers={"Referer": HDR["Referer"]}); r and say(r)
    r = dene("7 dun yeni oturum", oturum(), f(-1)); r and say(r)
    r = dene("8 2 gun once np=1", sc, f(-2)); r and say(r)
    r = dene("9 toplu day=-1 np=0 sortDir=1", sc, "-1", np=0, sort_dir=1); r and say(r)
    r = dene("10 bugun yine", sc, f(0)); r and say(r)


main()
