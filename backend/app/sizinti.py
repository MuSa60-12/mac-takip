"""Analiz girdisinden mac sonucu / skor / bitis bilgisi sizmasini onleyen filtre."""
from copy import deepcopy
from typing import Any, Dict, List, Tuple

# Gecmis (maç oncesi) arsiv ozet istatistikleri ve bunlardan turetilen pazar tahmini
# hedef macin sonucu degildir; icerikleri korunur.
KORUNAN_OZET_ALANLARI = {
    "benzer_maclar_arsiv",
    "lig_tabani_arsiv",
    "form_ev_arsiv",
    "form_dep_arsiv",
    "h2h_arsiv",
    "pazar_tahmini",
}

# Hedef maca ait skor, sonuc ve tamamlanma durumu alanlari (kucuk harf).
SIZINTI_ANAHTARLARI = {
    "skor",
    "skor_ev",
    "skor_dep",
    "iy",
    "iy_ev",
    "iy_dep",
    "ft_home",
    "ft_away",
    "ht_home",
    "ht_away",
    "score",
    "home_score",
    "away_score",
    "ht_score",
    "ft_score",
    "goller",
    "goals",
    "toplam_gol",
    "sonuc",
    "result",
    "outcome",
    "kazanan",
    "winner",
    "mac_sonucu",
    "iy_sonucu",
    "bitti",
    "finished",
    "is_finished",
    "tamamlandi",
    "durum",
    "status",
    "mac_durumu",
}


class SizintiHatasi(ValueError):
    """Analiz girdisinde izin verilmeyen mac sonucu/skor verisi tespit edildiginde firlatilir."""

    def __init__(self, alanlar: List[str]):
        self.alanlar = alanlar
        super().__init__(f"Sizinti tespit edildi, yasakli alanlar: {', '.join(alanlar)}")


def _tara_ve_temizle(veri: Any, yol: str, bulunan: List[str], temizle: bool) -> Any:
    if isinstance(veri, dict):
        out = {} if temizle else veri
        for k, v in veri.items():
            anahtar = str(k)
            tam_yol = f"{yol}.{anahtar}" if yol else anahtar
            if anahtar in KORUNAN_OZET_ALANLARI:
                if temizle:
                    out[k] = deepcopy(v)
                continue
            if anahtar.lower() in SIZINTI_ANAHTARLARI:
                bulunan.append(tam_yol)
                continue
            yeni_v = _tara_ve_temizle(v, tam_yol, bulunan, temizle)
            if temizle:
                out[k] = yeni_v
        return out
    if isinstance(veri, list):
        if temizle:
            return [_tara_ve_temizle(x, f"{yol}[]", bulunan, True) for x in veri]
        for x in veri:
            _tara_ve_temizle(x, f"{yol}[]", bulunan, False)
        return veri
    return veri


def sizinti_tara(baglam: Dict[str, Any]) -> List[str]:
    """Verideki mac sonucu/skor/bitis alanlarinin yollarini listeler."""
    bulunan: List[str] = []
    _tara_ve_temizle(baglam, "", bulunan, temizle=False)
    return bulunan


def sizinti_temizle(baglam: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Verinin derin kopyasindan sonuc/skor/bitis alanlarini cikarir."""
    bulunan: List[str] = []
    temiz = _tara_ve_temizle(baglam, "", bulunan, temizle=True)
    return temiz, bulunan


def sizinti_kontrol(baglam: Dict[str, Any], engelle: bool = False) -> Tuple[Dict[str, Any], List[str]]:
    """Sizinti kontrolu uygular. engelle=True ise yasakli alan varsa SizintiHatasi firlatir."""
    if engelle:
        bulunan = sizinti_tara(baglam)
        if bulunan:
            raise SizintiHatasi(bulunan)
        return deepcopy(baglam), []
    return sizinti_temizle(baglam)
