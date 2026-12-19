"""Dis yapay zeka saglayici istemcileri (Gemini, DeepSeek, Grok).

Her saglayici ortam degiskeninden API anahtarini okur; anahtar eksikse,
zaman asimi yasaniyorsa veya uzak API hata donerse istisna firlatmak yerine
guvenli fallback yanit nesnesi dondurur.
"""
from dataclasses import dataclass
import json
import os
import time
from typing import Any, Callable, Dict, Optional
import urllib.error
import urllib.parse
import urllib.request

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None

VARSAYILAN_ZAMAN_ASIMI = 25.0
VARSAYILAN_MAX_TOKEN = 900

ANALIZ_SISTEM_TALIMATI = (
    "Sen futbol oranlarını istatistiksel olarak yorumlayan bir analistsin. "
    "Yalnızca sana verilen sayılara dayan, sayı uydurma, verilmeyen bilgiyi (sakatlık, form, hava) bilmiyormuş gibi davran. "
    "Kesin sonuç tahmini verme, olasılık ve belirsizlik dili kullan, bahis tavsiyesi verme. "
    "Türkçe yaz, toplam en fazla 180 kelime, şu başlıklarla (kalın yazarak): "
    "**Özet**, **Oran hareketi**, **Geçmiş benzer maçlar**, **Dikkat**. "
    "guncel_oran_asamasi 'acilis' ise kapanış oranı henüz yoktur: oran hareketi bölümünde 'henüz kapanış oranı yok' de, hareket yorumlama. "
    "Benzer maç sayısı 30'un altındaysa güvenin düşük olduğunu söyle. "
    "Piyasanın ima ettiği olasılıkları ve benzer maçların gerçekleşme yüzdelerini karşılaştır, fark varsa belirt."
)


@dataclass
class SaglayiciYaniti:
    saglayici: str
    model: str
    basarili: bool
    metin: str = ""
    hata: Optional[str] = None
    fallback: bool = False
    sure_ms: int = 0

    def sozluk(self) -> Dict[str, Any]:
        return {
            "saglayici": self.saglayici,
            "model": self.model,
            "basarili": self.basarili,
            "fallback": self.fallback,
            "hata": self.hata,
            "sure_ms": self.sure_ms,
        }


def _zaman_asimi(varsayilan: float = VARSAYILAN_ZAMAN_ASIMI) -> float:
    try:
        v = float(os.environ.get("SAGLAYICI_ZAMAN_ASIMI", "") or varsayilan)
        return v if v > 0 else varsayilan
    except ValueError:
        return varsayilan


def _hata_ozet(govde: bytes) -> str:
    try:
        veri = json.loads(govde.decode("utf-8", "replace"))
        msg = (veri.get("error") or {}).get("message") or veri.get("message") or ""
    except Exception:
        msg = ""
    return str(msg)[:150]


def post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    """Ortak JSON POST yardimcisi (httpx varsa onu, yoksa urllib.request kullanir)."""
    if httpx is not None:
        resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {_hata_ozet(resp.content)}")
        return resp.json()

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={**headers, "content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as yanit:
            return json.loads(yanit.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {_hata_ozet(e.read() or b'')}") from e


def kullanici_istemi_olustur(baglam: Dict[str, Any]) -> str:
    return (
        "Mac verisi (JSON):\n"
        + json.dumps(baglam, ensure_ascii=False)
        + "\n\nBu veriye dayanarak analizi yaz."
    )


def _guvenli_fallback(
    saglayici: str,
    model: str,
    hata: str,
    t0: float,
    fallback_metin: str = "",
) -> SaglayiciYaniti:
    return SaglayiciYaniti(
        saglayici=saglayici,
        model=model,
        basarili=False,
        metin=fallback_metin,
        hata=hata[:180],
        fallback=True,
        sure_ms=int((time.monotonic() - t0) * 1000),
    )


def _openai_uyumlu_cagir(
    *,
    saglayici: str,
    env_anahtar: str,
    url: str,
    model: str,
    baglam: Dict[str, Any],
    sistem: str,
    timeout: Optional[float],
    fallback_metin: str,
    post_fn: Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]],
) -> SaglayiciYaniti:
    t0 = time.monotonic()
    anahtar = os.environ.get(env_anahtar, "").strip()
    if not anahtar:
        return _guvenli_fallback(saglayici, model, f"{env_anahtar} tanimli degil", t0, fallback_metin)

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": sistem},
            {"role": "user", "content": kullanici_istemi_olustur(baglam)},
        ],
        "max_tokens": VARSAYILAN_MAX_TOKEN,
        "temperature": 0.2,
    }
    headers = {"Authorization": f"Bearer {anahtar}"}
    sure = timeout if timeout is not None else _zaman_asimi()
    try:
        veri = post_fn(url, headers, payload, sure)
        secenekler = veri.get("choices") or []
        icerik = ((secenekler[0] if secenekler else {}).get("message") or {}).get("content") or ""
        metin = str(icerik).strip()
        if not metin:
            return _guvenli_fallback(saglayici, model, "bos yanit", t0, fallback_metin)
        return SaglayiciYaniti(
            saglayici=saglayici,
            model=model,
            basarili=True,
            metin=metin,
            sure_ms=int((time.monotonic() - t0) * 1000),
        )
    except (TimeoutError, OSError) as e:
        return _guvenli_fallback(saglayici, model, f"zaman asimi/ag hatasi ({type(e).__name__})", t0, fallback_metin)
    except Exception as e:
        return _guvenli_fallback(saglayici, model, f"{type(e).__name__}: {e}", t0, fallback_metin)


def gemini_cagir(
    baglam: Dict[str, Any],
    *,
    sistem: str = ANALIZ_SISTEM_TALIMATI,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
    fallback_metin: str = "",
    post_fn: Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]] = post_json,
) -> SaglayiciYaniti:
    t0 = time.monotonic()
    model_adi = (model or os.environ.get("GEMINI_MODEL") or os.environ.get("ANALIZ_MODEL") or "gemini-3.5-flash-lite").removeprefix("models/")
    anahtar = os.environ.get("GEMINI_API_KEY", "").strip()
    if not anahtar:
        return _guvenli_fallback("gemini", model_adi, "GEMINI_API_KEY tanimli degil", t0, fallback_metin)

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model_adi, safe='')}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": sistem}]},
        "contents": [{"role": "user", "parts": [{"text": kullanici_istemi_olustur(baglam)}]}],
        "generationConfig": {"maxOutputTokens": VARSAYILAN_MAX_TOKEN},
    }
    headers = {"x-goog-api-key": anahtar}
    sure = timeout if timeout is not None else _zaman_asimi()
    try:
        veri = post_fn(url, headers, payload, sure)
        adaylar = veri.get("candidates") or []
        parcalar = (((adaylar[0] if adaylar else {}).get("content") or {}).get("parts")) or []
        metin = "".join(p.get("text", "") for p in parcalar if isinstance(p.get("text"), str)).strip()
        if not metin:
            return _guvenli_fallback("gemini", model_adi, "bos yanit", t0, fallback_metin)
        return SaglayiciYaniti(
            saglayici="gemini",
            model=model_adi,
            basarili=True,
            metin=metin,
            sure_ms=int((time.monotonic() - t0) * 1000),
        )
    except (TimeoutError, OSError) as e:
        return _guvenli_fallback("gemini", model_adi, f"zaman asimi/ag hatasi ({type(e).__name__})", t0, fallback_metin)
    except Exception as e:
        return _guvenli_fallback("gemini", model_adi, f"{type(e).__name__}: {e}", t0, fallback_metin)


def deepseek_cagir(
    baglam: Dict[str, Any],
    *,
    sistem: str = ANALIZ_SISTEM_TALIMATI,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
    fallback_metin: str = "",
    post_fn: Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]] = post_json,
) -> SaglayiciYaniti:
    model_adi = model or os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat"
    url = os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1/chat/completions"
    return _openai_uyumlu_cagir(
        saglayici="deepseek",
        env_anahtar="DEEPSEEK_API_KEY",
        url=url,
        model=model_adi,
        baglam=baglam,
        sistem=sistem,
        timeout=timeout,
        fallback_metin=fallback_metin,
        post_fn=post_fn,
    )


def grok_cagir(
    baglam: Dict[str, Any],
    *,
    sistem: str = ANALIZ_SISTEM_TALIMATI,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
    fallback_metin: str = "",
    post_fn: Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]] = post_json,
) -> SaglayiciYaniti:
    model_adi = model or os.environ.get("GROK_MODEL") or "grok-3-mini"
    url = os.environ.get("GROK_BASE_URL") or "https://api.x.ai/v1/chat/completions"
    return _openai_uyumlu_cagir(
        saglayici="grok",
        env_anahtar="GROK_API_KEY",
        url=url,
        model=model_adi,
        baglam=baglam,
        sistem=sistem,
        timeout=timeout,
        fallback_metin=fallback_metin,
        post_fn=post_fn,
    )
