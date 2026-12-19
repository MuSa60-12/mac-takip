"""EVREN orkestratoru: Storm, Gemini, DeepSeek ve Grok analizlerini birlestirir."""
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

try:
    from .saglayicilar import SaglayiciYaniti, deepseek_cagir, gemini_cagir, grok_cagir
    from .sizinti import sizinti_kontrol
except ImportError:
    from saglayicilar import SaglayiciYaniti, deepseek_cagir, gemini_cagir, grok_cagir
    from sizinti import sizinti_kontrol

EVREN_SURUM = "EVREN v1"
MOTOR_ADLARI = {"gemini": "Gemini", "deepseek": "DeepSeek", "grok": "Grok"}


def _varsayilan_saglayicilar() -> Dict[str, Callable[[Dict[str, Any]], SaglayiciYaniti]]:
    return {
        "gemini": gemini_cagir,
        "deepseek": deepseek_cagir,
        "grok": grok_cagir,
    }


def evren_analiz(
    baglam: Dict[str, Any],
    storm_fn: Callable[[Dict[str, Any]], str],
    *,
    saglayicilar: Optional[Dict[str, Callable[[Dict[str, Any]], SaglayiciYaniti]]] = None,
    kati_sizinti: bool = False,
) -> Dict[str, Any]:
    """Sizinti kontrolunden gecirilmis baglam uzerinde Storm + Gemini/DeepSeek/Grok calistirir.

    Dis saglayicilarin tumu anahtarsizsa veya hata verirse guvenli sekilde Storm tabanli
    fallback analizi uretir.
    """
    temiz_baglam, temizlenen = sizinti_kontrol(baglam, engelle=kati_sizinti)
    storm_metni = storm_fn(temiz_baglam)

    cagiricilar = saglayicilar if saglayicilar is not None else _varsayilan_saglayicilar()
    sonuclar: Dict[str, SaglayiciYaniti] = {}
    if cagiricilar:
        with ThreadPoolExecutor(max_workers=len(cagiricilar)) as havuz:
            isler = {ad: havuz.submit(fn, temiz_baglam) for ad, fn in cagiricilar.items()}
            for ad, is_ in isler.items():
                try:
                    sonuclar[ad] = is_.result()
                except Exception as e:
                    sonuclar[ad] = SaglayiciYaniti(
                        saglayici=ad,
                        model="-",
                        basarili=False,
                        hata=f"{type(e).__name__}: {e}"[:180],
                        fallback=True,
                    )

    aktif = [ad for ad, y in sonuclar.items() if y.basarili and y.metin]
    yedek_kalan = [ad for ad, y in sonuclar.items() if not (y.basarili and y.metin)]

    katilimci_ozet: Dict[str, Dict[str, Any]] = {
        "storm": {"saglayici": "storm", "model": "Storm v1", "basarili": True, "fallback": False, "hata": None}
    }
    for ad, y in sonuclar.items():
        katilimci_ozet[ad] = y.sozluk()

    if not aktif:
        durum_satiri = (
            "**EVREN Durumu**\n"
            "Harici yapay zeka sağlayıcılarına ulaşılamadı veya API anahtarı tanımlı değil; "
            "Storm istatistik tabanı ile güvenli yedek (fallback) analiz döndürüldü."
        )
        birlesik_metin = f"{durum_satiri}\n\n{storm_metni}"
        return {
            "metin": birlesik_metin,
            "model": f"{EVREN_SURUM} (storm fallback)",
            "motor": "evren",
            "onbellek": False,
            "fallback": True,
            "katilimcilar": katilimci_ozet,
            "sizinti": {
                "durum": "temizlendi" if temizlenen else "temiz",
                "temizlenen_alanlar": temizlenen,
            },
        }

    katilan_adlar = ["Storm"] + [MOTOR_ADLARI.get(ad, ad) for ad in aktif]
    bolumler: List[str] = [
        "**EVREN Sentezi**\n"
        + f"Katılan motorlar: {', '.join(katilan_adlar)}."
        + (f" Yedeklenen (erişilemeyen): {', '.join(MOTOR_ADLARI.get(ad, ad) for ad in yedek_kalan)}." if yedek_kalan else "")
    ]
    for ad in aktif:
        y = sonuclar[ad]
        baslik = MOTOR_ADLARI.get(ad, ad)
        bolumler.append(f"**{baslik} ({y.model})**\n{y.metin}")
    bolumler.append(f"**Storm İstatistik Tabanı**\n{storm_metni}")

    return {
        "metin": "\n\n".join(bolumler),
        "model": f"{EVREN_SURUM} ({'+'.join(['storm'] + aktif)})",
        "motor": "evren",
        "onbellek": False,
        "fallback": False,
        "katilimcilar": katilimci_ozet,
        "sizinti": {
            "durum": "temizlendi" if temizlenen else "temiz",
            "temizlenen_alanlar": temizlenen,
        },
    }
