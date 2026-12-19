"""English -> Thai. Engines: google (free, no key) or gemini (API key). Results are cached."""
import json
import re
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

import requests

PROMPT = (
    "You translate English video game text into natural, fluent Thai for a Thai player. "
    "Translate the meaning, not word by word: idioms and battle shouts must sound like real Thai "
    "(e.g. 'Hold the line!' in a fight = 'ต้านไว้!'). Keep the tone and personality of the speaker, "
    "and keep Thai pronouns consistent with the previous lines. Keep names of characters, places and "
    "items as in the glossary when given; otherwise keep proper names in English. "
    "Keep line breaks between paragraphs. The text comes from OCR and may contain small "
    "reading errors: fix them silently. Output only the Thai translation of the new text, nothing else."
)


# scripts that never belong in an English -> Thai translation (Arabic, Cyrillic, Greek, Hebrew,
# Devanagari, CJK, Japanese kana, Hangul...)
FOREIGN = re.compile(r"[\u0370-\u03FF\u0400-\u04FF\u0590-\u05FF\u0600-\u06FF\u0900-\u097F"
                     r"\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")
THAI_STUTTER = re.compile(r"([\u0E01-\u0E45\u0E47-\u0E4E]{1,3})\1{2,}")   # "ดาดาดา" (ๆ is fine)
SRC_REPEAT = re.compile(r"(\w{1,3})\1{2,}|\b(\w+)(?:[\s,!.\-]+\2\b){2,}", re.I)  # "hahaha", "go go go" are fine


def looks_broken(src: str, out: str) -> bool:
    """Signs of a model glitch: letters from another alphabet, or a syllable stuck on repeat."""
    if FOREIGN.search(out) and not FOREIGN.search(src):
        return True
    return bool(THAI_STUTTER.search(out)) and not SRC_REPEAT.search(src)


class Translator:
    def __init__(self, cfg: dict, base: Path):
        self.cfg = cfg  # shared dict: settings changes apply immediately
        self.cache = OrderedDict()
        self.history = deque(maxlen=20)  # recent subtitle lines (English) for context
        self.lock = threading.Lock()
        self.session = requests.Session()
        self.no_thinking_cfg = set()  # models that reject thinkingConfig
        self.pause_until = {}  # model -> time; after quota/overload errors skip that model for a while
        gpath = base / "glossary.json"
        self.glossary = json.loads(gpath.read_text(encoding="utf-8")) if gpath.exists() else {}

    def engine(self) -> str:
        if self.cfg.get("translator") == "gemini" and self.cfg.get("gemini_api_key"):
            return "gemini"
        return "google"

    def translate(self, text: str, subtitle: bool = False) -> str:
        """subtitle=True: use and remember previous lines as context."""
        with self.lock:
            text = text.strip()
            if not text:
                return ""
            engine = self.engine()
            key = (engine, text)
            if key in self.cache:
                self.cache.move_to_end(key)
                out = self.cache[key]
            elif engine == "gemini":
                out, ok = self._gemini_chain(text, list(self.history) if subtitle else [], subtitle)
                if not ok:
                    key = None  # Google fallback: do not cache, try Gemini again next time
            else:
                out = self._google(text)
            if key:
                self.cache[key] = out
                if len(self.cache) > 2000:
                    self.cache.popitem(last=False)
            if subtitle:
                self.history.append(text)
            return out

    def models(self) -> list:
        """Main model first, then backups (each has its own free quota)."""
        chain = [self.cfg.get("gemini_model", "gemini-2.5-flash")]
        for m in self.cfg.get("gemini_fallback_models", []):
            if m and m not in chain:
                chain.append(m)
        return chain

    def _gemini_chain(self, text: str, history: list, subtitle: bool):
        """Try each model in order; skip paused ones; Google if all fail."""
        now, last_err = time.time(), "ทุกรุ่นพักชั่วคราว (โควตา/คนใช้เยอะ)"
        models = self.models()
        if len(models) == 1:
            models = models * 2  # no backup model: retry the same one once if the output is broken
        first_broken = None
        for m in models:
            if now < self.pause_until.get(m, 0):
                continue
            try:
                out = self._gemini(text, history, model=m, timeout=8 if subtitle else 60,
                                   careful=not subtitle)
                if not looks_broken(text, out):
                    return out, True
                first_broken = first_broken or out  # glitch: try the next model
                last_err = f"{m}: คำแปลมีตัวอักษรผิดปกติ"
                continue
            except Exception as e:
                msg = str(e)
                if "429" in msg:  # quota: daily limit -> 1 hour, per-minute limit -> 1 minute
                    self.pause_until[m] = now + (3600 if "day" in msg.lower() else 60)
                elif "503" in msg or "timed out" in msg.lower():
                    self.pause_until[m] = now + 30
                last_err = f"{m}: {msg[:100]}"
        if first_broken:
            return first_broken, True  # every try glitched: a small glitch beats a stiff Google line
        return self._google(text) + f"\n[Gemini: {last_err} → ใช้ Google แทน]", False

    def _google(self, text: str) -> str:
        out = []
        for p in text.split("\n\n"):
            if not p.strip():
                continue
            r = self.session.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "en", "tl": "th", "dt": "t", "q": p[:4500]},
                timeout=10)
            r.raise_for_status()
            out.append("".join(seg[0] for seg in r.json()[0] if seg and seg[0]))
        return "\n\n".join(out)

    def _gemini(self, text: str, history: list, key: str = None, model: str = None, timeout: int = 30,
                careful: bool = False) -> str:
        """careful=True (documents): let the model think a little first; fewer glitches, a bit slower."""
        cfg = self.cfg
        system = PROMPT
        if cfg.get("game_info", "").strip():
            system += f"\nAbout the game: {cfg['game_info'].strip()}"
        terms = {k: v for k, v in self.glossary.items() if not k.startswith("_")}
        if terms:
            system += "\nGlossary (English -> Thai):\n" + "\n".join(f"{k} -> {v}" for k, v in terms.items())
        n = int(cfg.get("context_lines", 4))
        user = text
        if history and n > 0:
            prev = "\n".join(history[-n:])
            user = f"Previous lines (context only, do not translate):\n{prev}\n\nNew text to translate:\n{text}"
        model = model or cfg.get("gemini_model", "gemini-2.5-flash")
        gen = dict(cfg.get("gemini_generation_config", {"temperature": 0.1}))
        if careful:
            gen["thinkingConfig"] = {"thinkingLevel": "low"}
        if (model, careful) in self.no_thinking_cfg:
            gen.pop("thinkingConfig", None)
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": gen,
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key or cfg["gemini_api_key"]}
        r = self.session.post(url, headers=headers, json=body, timeout=timeout)
        if r.status_code == 400 and "thinkingConfig" in gen:
            # some models do not accept this setting: retry without it and remember
            self.no_thinking_cfg.add((model, careful))
            gen.pop("thinkingConfig")
            r = self.session.post(url, headers=headers, json=body, timeout=timeout)
        if r.status_code != 200:
            raise RuntimeError(_error(r))
        parts = r.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()

    def list_models(self, key: str) -> list:
        """Gemini models that can generate text, newest names first."""
        r = self.session.get("https://generativelanguage.googleapis.com/v1beta/models",
                             headers={"x-goog-api-key": key}, params={"pageSize": 1000}, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(_error(r))
        names = [m["name"].removeprefix("models/") for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])
                 and m["name"].startswith("models/gemini")
                 and not any(x in m["name"] for x in ("embedding", "image", "tts", "audio", "live"))]
        return sorted(set(names), reverse=True)

    def test_gemini(self, key: str, model: str) -> str:
        """Used by the settings window. Returns the Thai text or raises."""
        return self._gemini("Hold the line! They are coming from the east.", [], key=key, model=model)


def _error(r) -> str:
    try:
        msg = r.json()["error"]["message"]
    except Exception:
        msg = r.text[:200]
    return f"HTTP {r.status_code}: {msg}"
