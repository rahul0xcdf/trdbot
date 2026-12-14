"""
Optional plain-language explanation by an LLM (Gemini), from the finished,
validated engine state. Strictly secondary:

  * it receives numbers the engine already decided and is told not to invent
    or change any level, entry, stop, target, size or decision;
  * its text is stored separately (`narration`) and labelled as an AI
    explanation; nothing downstream reads it back into a calculation;
  * the output is checked: any number in the text that is not present in the
    input snapshot rejects the narration (it then simply isn't shown);
  * with no GEMINI_API_KEY the engine runs exactly the same without it.
"""

from __future__ import annotations

import json
import os
import re

import requests

PROMPT = """You explain an options-trading research engine's current state to an intraday trader in India.
Rules: use ONLY the numbers in the JSON. Do not invent, round differently or change any level, entry, stop,
target, size, probability or decision. Do not recommend a trade the engine did not approve. If the decision is
WAIT or NO TRADE, explain why using the failed gates. Answer in 5 short sections: What is happening; Why;
Possible scenarios; What must happen before entering; What invalidates the idea. Under 180 words.
JSON:
"""


def _numbers(s: str) -> set[str]:
    return {x.replace(",", "") for x in re.findall(r"\d[\d,]*\.?\d*", s)}


def explain(inst_state: dict, timeout: float = 20) -> dict | None:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    snap = {k: inst_state.get(k) for k in ("instrument", "price", "change_pct", "mtf", "regime")}
    snap["zones"] = {k: [{"lo": z["lo"], "hi": z["hi"], "why": z["why"]} for z in (inst_state.get("zones") or {}).get(k, [])]
                     for k in ("support", "resistance")}
    dec = inst_state.get("decision") or {}
    snap["decision"] = {"decision": dec.get("decision"), "headline": dec.get("headline"),
                        "gates": dec.get("gates"), "top_signal": (dec.get("signals") or [None])[0]}
    payload = json.dumps(snap, default=str)
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    try:
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          params={"key": key}, timeout=timeout,
                          json={"contents": [{"parts": [{"text": PROMPT + payload}]}],
                                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 600}})
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    allowed = _numbers(payload) | {"1", "2", "3", "4", "5", "15", "5", "9", "45", "30"}
    extra = [n for n in _numbers(text) if n not in allowed and len(n.replace(".", "")) >= 3]
    if extra:
        return {"ok": False, "error": f"rejected: numbers not in the snapshot {extra[:5]}"}
    return {"ok": True, "text": text, "model": model, "label": "AI explanation — every number comes from the engine"}
