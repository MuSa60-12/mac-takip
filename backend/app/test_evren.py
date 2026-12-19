import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.evren import evren_analiz
from app.saglayicilar import SaglayiciYaniti, gemini_cagir
from app.sizinti import SizintiHatasi, sizinti_kontrol, sizinti_tara, sizinti_temizle


def ornek_baglam(sizintili: bool = False):
    veri = {
        "mac": {
            "lig": "Süper Lig",
            "ulke": "Türkiye",
            "tarih": "2026-12-18T20:00:00+03:00",
            "ev": "Takım A",
            "deplasman": "Takım B",
        },
        "acilis_oranlari": {"ms1": 2.10, "msx": 3.20, "ms2": 3.40},
        "guncel_oranlar": {"ms1": 1.95, "msx": 3.30, "ms2": 3.70},
        "guncel_oran_asamasi": "kapanis",
        "ima_edilen_olasilik_yuzde": {"ev": 47.6, "beraberlik": 28.1, "deplasman": 24.3, "marj_yuzde": 7.5},
        "benzer_maclar_arsiv": {
            "mac_sayisi": 42,
            "ev_yuzde": 50.0,
            "beraberlik_yuzde": 26.2,
            "deplasman_yuzde": 23.8,
            "ust25_yuzde": 54.8,
            "kg_var_yuzde": 52.4,
            "gol_ortalamasi": 2.71,
            "oran_bandi_yuzde": 5,
        },
        "lig_tabani_arsiv": {
            "mac_sayisi": 320,
            "ev_yuzde": 45.0,
            "beraberlik_yuzde": 27.0,
            "deplasman_yuzde": 28.0,
            "ust25_yuzde": 51.0,
            "kg_var_yuzde": 50.0,
            "gol_ortalamasi": 2.60,
        },
    }
    if sizintili:
        veri["bitti"] = True
        veri["skor"] = [2, 1]
        veri["mac"]["skor_ev"] = 2
        veri["mac"]["skor_dep"] = 1
        veri["mac"]["durum"] = "MS"
    return veri


def sahte_storm(b):
    return f"**Özet**\n{b['mac']['ev']} - {b['mac']['deplasman']} için Storm istatistik özeti."


class SizintiTest(unittest.TestCase):
    def test_temiz_veri_degismez_ve_arsiv_korunur(self):
        ham = ornek_baglam(sizintili=False)
        self.assertEqual(sizinti_tara(ham), [])
        temiz, temizlenen = sizinti_temizle(ham)
        self.assertEqual(temizlenen, [])
        self.assertEqual(temiz["benzer_maclar_arsiv"]["ev_yuzde"], 50.0)
        self.assertEqual(temiz["lig_tabani_arsiv"]["mac_sayisi"], 320)

    def test_sizintili_alanlar_temizlenir(self):
        ham = ornek_baglam(sizintili=True)
        temiz, temizlenen = sizinti_temizle(ham)
        self.assertCountEqual(
            temizlenen,
            ["bitti", "skor", "mac.skor_ev", "mac.skor_dep", "mac.durum"],
        )
        self.assertNotIn("bitti", temiz)
        self.assertNotIn("skor", temiz)
        self.assertNotIn("skor_ev", temiz["mac"])
        self.assertIn("ev", temiz["mac"])

    def test_engelle_modu_hata_firlatir(self):
        ham = ornek_baglam(sizintili=True)
        with self.assertRaises(SizintiHatasi) as ctx:
            sizinti_kontrol(ham, engelle=True)
        self.assertIn("skor", ctx.exception.alanlar)


class SaglayiciTest(unittest.TestCase):
    def test_anahtar_yoksa_guvenli_fallback(self):
        baglam = ornek_baglam()
        with patch.dict(os.environ, {}, clear=True):
            yanit = gemini_cagir(baglam, fallback_metin="yedek")
        self.assertFalse(yanit.basarili)
        self.assertTrue(yanit.fallback)
        self.assertEqual(yanit.metin, "yedek")
        self.assertIn("tanimli degil", yanit.hata)

    def test_zaman_asimi_ve_http_hatasi_fallback(self):
        baglam = ornek_baglam()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "g-key"}, clear=True):
            def timeout_post(*_args, **_kwargs):
                raise TimeoutError("zaman doldu")

            def http_err_post(*_args, **_kwargs):
                raise RuntimeError("HTTP 503: servis mesgul")

            t = gemini_cagir(baglam, post_fn=timeout_post)
            h = gemini_cagir(baglam, post_fn=http_err_post)
        self.assertFalse(t.basarili)
        self.assertTrue(t.fallback)
        self.assertIn("zaman asimi", t.hata)
        self.assertFalse(h.basarili)
        self.assertIn("HTTP 503", h.hata)

    def test_basarili_gemini_cagrisi(self):
        baglam = ornek_baglam()
        cagrilar = []

        def ok_post(url, headers, payload, timeout):
            cagrilar.append((url, headers, payload, timeout))
            return {"candidates": [{"content": {"parts": [{"text": "Gemini analizi."}]}}]}

        with patch.dict(os.environ, {"GEMINI_API_KEY": "g-key"}, clear=True):
            g = gemini_cagir(baglam, post_fn=ok_post)

        self.assertTrue(g.basarili and not g.fallback)
        self.assertEqual(g.metin, "Gemini analizi.")
        self.assertIn("generativelanguage.googleapis.com", cagrilar[0][0])
        self.assertEqual(cagrilar[0][1]["x-goog-api-key"], "g-key")


class EvrenTest(unittest.TestCase):
    def test_gemini_basarisizsa_storm_fallback(self):
        ham = ornek_baglam(sizintili=True)
        with patch.dict(os.environ, {}, clear=True):
            sonuc = evren_analiz(ham, sahte_storm)

        self.assertEqual(sonuc["motor"], "evren")
        self.assertTrue(sonuc["fallback"])
        self.assertEqual(sonuc["model"], "EVREN v1 (storm fallback)")
        self.assertIn("Storm istatistik özeti", sonuc["metin"])
        self.assertEqual(sonuc["sizinti"]["durum"], "temizlendi")
        self.assertIn("skor", sonuc["sizinti"]["temizlenen_alanlar"])
        self.assertTrue(sonuc["katilimcilar"]["storm"]["basarili"])
        self.assertTrue(sonuc["katilimcilar"]["gemini"]["fallback"])
        self.assertEqual(sorted(sonuc["katilimcilar"]), ["gemini", "storm"])

    def test_gemini_basarili_ve_sizintisiz_girdi_garantisi(self):
        gorulen_girdiler = []

        def ok_gemini(b):
            gorulen_girdiler.append(b)
            return SaglayiciYaniti("gemini", "gemini-3.5-flash-lite", True, "Gemini yorumu.")

        ham = ornek_baglam(sizintili=True)
        sonuc = evren_analiz(ham, sahte_storm, saglayicilar={"gemini": ok_gemini})

        self.assertFalse(sonuc["fallback"])
        self.assertEqual(sonuc["model"], "EVREN v1 (storm+gemini)")
        self.assertIn("Gemini yorumu.", sonuc["metin"])
        self.assertIn("Storm istatistik özeti", sonuc["metin"])
        for g in gorulen_girdiler:
            self.assertEqual(sizinti_tara(g), [])

    def test_kismi_basari_ek_motor_hatasi_akisi_kirmaz(self):
        def ok_gemini(b):
            return SaglayiciYaniti("gemini", "gemini-3.5-flash-lite", True, "Gemini yorumu.")

        def fail_ek(b):
            return SaglayiciYaniti("ek_motor", "-", False, "", "timeout", True)

        def patlayan(b):
            raise RuntimeError("beklenmeyen")

        sonuc = evren_analiz(
            ham := ornek_baglam(),
            sahte_storm,
            saglayicilar={"gemini": ok_gemini, "ek_motor": fail_ek, "patlayan": patlayan},
        )
        self.assertFalse(sonuc["fallback"])
        self.assertEqual(sonuc["model"], "EVREN v1 (storm+gemini)")
        self.assertIn("Yedeklenen (erişilemeyen): ek_motor, patlayan", sonuc["metin"])
        self.assertFalse(sonuc["katilimcilar"]["patlayan"]["basarili"])
        self.assertTrue(ham["mac"]["ev"])

    def test_kati_sizinti_modu_engeller(self):
        ham = ornek_baglam(sizintili=True)
        with self.assertRaises(SizintiHatasi):
            evren_analiz(ham, sahte_storm, saglayicilar={}, kati_sizinti=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
