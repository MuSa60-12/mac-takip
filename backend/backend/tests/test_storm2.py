from pathlib import Path
import sys
import unittest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.sizinti import sizinti_tara, sizinti_temizle
from app.storm2 import (
    beklenen_goller,
    h2h_ozeti,
    pazar_tahmini,
    poisson_pazarlari,
    takim_ozeti,
)


def satir(ev, dep, se, sd, ie=None, idp=None):
    return {"ev_id": ev, "dep_id": dep, "skor_ev": se, "skor_dep": sd, "iy_ev": ie, "iy_dep": idp}


def baglam(form=True, h2h=True, benzer=True):
    ev_satir = [satir(1, 9, 2, 0, 1, 0), satir(8, 1, 1, 1, 0, 1), satir(1, 7, 3, 2, 2, 0),
                satir(6, 1, 0, 1, 0, 0), satir(1, 5, 1, 0, 1, 0), satir(4, 1, 2, 2, 1, 1)] * 2
    dep_satir = [satir(2, 9, 1, 0, 0, 0), satir(8, 2, 2, 1, 1, 0), satir(2, 7, 0, 0, 0, 0),
                 satir(6, 2, 1, 3, 0, 2), satir(2, 5, 1, 1, 1, 0), satir(4, 2, 0, 1, 0, 0)] * 2
    return {
        "mac": {"ev": "Takım A", "deplasman": "Takım B"},
        "guncel_oranlar": {
            "ms1": 2.0, "msx": 3.2, "ms2": 3.6,
            "au15_alt": 3.2, "au15_ust": 1.25, "au25_alt": 1.8, "au25_ust": 1.9, "au35_alt": 1.3, "au35_ust": 3.3,
            "kg_var": 1.8, "kg_yok": 1.9, "iyau15_alt": 1.5, "iyau15_ust": 2.4,
        },
        "ima_edilen_olasilik_yuzde": {"ev": 46.0, "beraberlik": 28.5, "deplasman": 25.5, "marj_yuzde": 9.0},
        "benzer_maclar_arsiv": {
            "mac_sayisi": 80, "ev_yuzde": 47.0, "beraberlik_yuzde": 28.0, "deplasman_yuzde": 25.0,
            "ust25_yuzde": 50.0, "kg_var_yuzde": 52.0,
        } if benzer else None,
        "form_ev_arsiv": takim_ozeti(ev_satir, 1) if form else None,
        "form_dep_arsiv": takim_ozeti(dep_satir, 2) if form else None,
        "h2h_arsiv": h2h_ozeti([satir(1, 2, 2, 1, 1, 0), satir(2, 1, 0, 0, 0, 0), satir(1, 2, 1, 1, 0, 1),
                                satir(2, 1, 1, 2, 1, 1)], 1) if h2h else None,
    }


class OzetTest(unittest.TestCase):
    def test_takim_ozeti_hangi_tarafta_olursa_olsun_dogru_sayar(self):
        o = takim_ozeti([satir(1, 9, 2, 0), satir(8, 1, 1, 3), satir(1, 7, 1, 1)], 1)
        self.assertEqual((o["mac_sayisi"], o["galibiyet"], o["beraberlik"], o["maglubiyet"]), (3, 2, 1, 0))
        self.assertEqual((o["atilan_gol"], o["yenilen_gol"]), (6, 2))
        self.assertEqual(o["son5"], "GGB")
        self.assertEqual(o["ust25_yuzde"], 33.3)  # yalnizca 1-3 (toplam 4) 2,5 ustu

    def test_takim_ozeti_bos_veya_baska_takim(self):
        self.assertIsNone(takim_ozeti([], 1))
        self.assertIsNone(takim_ozeti([satir(5, 6, 1, 0)], 1))
        self.assertIsNone(takim_ozeti([satir(1, 6, None, None)], 1))

    def test_h2h_ev_takimi_acisindan(self):
        h = h2h_ozeti([satir(1, 2, 2, 1), satir(2, 1, 3, 0), satir(2, 1, 1, 1)], 1)
        self.assertEqual((h["ev_galibiyet"], h["beraberlik"], h["dep_galibiyet"]), (1, 1, 1))
        self.assertEqual(h["gol_ortalamasi"], 2.67)
        self.assertIsNone(h["iy_ust15_yuzde"])  # iy skoru yok

    def test_beklenen_goller_az_mac_varsa_yok(self):
        az = takim_ozeti([satir(1, 9, 1, 0)] * 3, 1)
        self.assertIsNone(beklenen_goller(az, az))


class PoissonTest(unittest.TestCase):
    def test_olasiliklar_tutarli(self):
        p = poisson_pazarlari(1.5, 1.1)
        self.assertAlmostEqual(sum(p["ms"]), 100.0, places=6)
        self.assertGreater(p["ms"][0], p["ms"][2])
        self.assertGreater(p["ust"][1.5], p["ust"][2.5])
        self.assertGreater(p["ust"][2.5], p["ust"][3.5])
        self.assertTrue(0 < p["kg"] < 100)


class PazarTest(unittest.TestCase):
    def test_tum_sinyallerle_pazarlar_uretilir(self):
        pz = pazar_tahmini(baglam())
        self.assertEqual([p["kod"] for p in pz], ["ms", "au15", "au25", "au35", "kg", "iyau15"])
        for p in pz:
            self.assertAlmostEqual(sum(s["olasilik"] for s in p["secenekler"]), 100.0, delta=0.2)
            self.assertIn("piyasa", p["sinyaller"])
        ms = pz[0]
        self.assertEqual(ms["sinyal_sayisi"], 4)
        self.assertEqual(set(ms["sinyaller"]), {"piyasa", "benzer", "form", "h2h"})

    def test_form_ve_h2h_yoksa_piyasa_ve_benzerle_calisir(self):
        pz = pazar_tahmini(baglam(form=False, h2h=False))
        ms = pz[0]
        self.assertEqual(set(ms["sinyaller"]), {"piyasa", "benzer"})
        iy = [p for p in pz if p["kod"] == "iyau15"][0]
        self.assertEqual(set(iy["sinyaller"]), {"piyasa"})
        self.assertEqual(iy["uyum"], "tek sinyal")

    def test_piyasada_acik_olmayan_pazar_atlanir(self):
        b = baglam()
        for k in ("au35_alt", "au35_ust", "kg_var", "kg_yok"):
            b["guncel_oranlar"].pop(k, None)
        kodlar = [p["kod"] for p in pazar_tahmini(b)]
        self.assertNotIn("au35", kodlar)
        self.assertNotIn("kg", kodlar)

    def test_tek_yonlu_sinyal_piyasayi_tek_basina_asamaz(self):
        # piyasa dominant (%50): tek sinyal en iyi secenegi asiri degistirmez
        b = baglam()
        pz = pazar_tahmini(b)
        for p in pz:
            self.assertLess(abs(p["piyasadan_fark_puan"]), 15)


class SizintiAlanlariTest(unittest.TestCase):
    def test_mac_oncesi_ozet_alanlari_temizlenmez(self):
        b = baglam()
        b["pazar_tahmini"] = pazar_tahmini(b)
        temiz, temizlenen = sizinti_temizle(b)
        self.assertEqual(temizlenen, [])
        self.assertEqual(sizinti_tara(b), [])
        self.assertIsNotNone(temiz["form_ev_arsiv"])
        self.assertIsNotNone(temiz["h2h_arsiv"])
        self.assertTrue(temiz["pazar_tahmini"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
