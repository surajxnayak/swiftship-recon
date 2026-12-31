"""Stretch: an LLM-written diagnosis, with a grounding check and a template fallback.

The LLM is never trusted with a number. The flow is:

    1. The template diagnosis (comms.diagnosis) is built from the database. It always exists.
    2. If an API key is configured, the LLM is asked to REWRITE those facts for a VP of Operations.
       It is told to keep every ID, date, dollar figure and number exactly, in the same order.
    3. The answer goes through the same code check as everything else (grounding.check_text),
       scoped to this exception, and is also compared with the template fact by fact: every ID,
       money figure, date and number must be identical and in the same order, and it may not
       introduce a number written in words. The LLM may change the words, never the facts.
    4. If there is no key, the call fails in any way, times out, or the check fails, the template
       is used and the reason is shown. The user always gets a correct diagnosis.

Configuration (environment variables, or Streamlit secrets with the same names):

    LLM_API_KEY    required to turn the LLM on
    LLM_BASE_URL   any OpenAI-compatible chat completions endpoint
                   (default https://api.groq.com/openai/v1)
    LLM_MODEL      model name at that provider (default llama-3.3-70b-versatile)

Only the Python standard library is used for the HTTP call.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request

from . import comms, grounding

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
TIMEOUT_SECONDS = 20

SYSTEM_PROMPT = (
    "You rewrite incident diagnoses for the VP of Operations of a logistics company. "
    "You are given a verified diagnosis. Rewrite it in plainer, warmer English, sentence by sentence, in the same order: "
    "what happened, why, what it costs, what was invoiced against the contract, and what happens next. "
    "Rules: keep every ID, every date and time, every dollar figure, every percentage and every other number "
    "exactly as written and in the same order. Leave none out. Write numbers as digits, never as words. "
    "Do not add, change, round or calculate any number. Do not mention anything that is not in the diagnosis. "
    "No headings, no bullet points, no jargon."
)


class LlmError(RuntimeError):
    pass


def llm_config() -> dict | None:
    """The LLM settings, or None when no API key is configured (which turns the LLM off)."""
    key = os.environ.get("LLM_API_KEY", "").strip()
    if not key:
        return None
    return {
        "api_key": key,
        "base_url": os.environ.get("LLM_BASE_URL", "").strip().rstrip("/") or DEFAULT_BASE_URL,
        "model": os.environ.get("LLM_MODEL", "").strip() or DEFAULT_MODEL,
    }


def call_llm(user_prompt: str, cfg: dict, timeout: int = TIMEOUT_SECONDS) -> str:
    """One chat-completions call. Raises LlmError for any failure so the caller can fall back."""
    payload = json.dumps({
        "model": cfg["model"],
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_prompt}],
    }).encode("utf-8")
    if not str(cfg["base_url"]).lower().startswith(("https://", "http://")):
        raise LlmError("LLM_BASE_URL must start with https://")
    try:
        request = urllib.request.Request(
            cfg["base_url"] + "/chat/completions", data=payload, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg['api_key']}",
                     "User-Agent": "swiftship-recon/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as err:
        raise LlmError(f"the API answered HTTP {err.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as err:
        raise LlmError(f"the API could not be reached ({type(err).__name__})") from None
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise LlmError("the API answer was not in the expected format") from None
    except Exception as err:   # noqa: BLE001 - deliberate: whatever goes wrong with the call, the template is used
        raise LlmError(f"the call failed ({type(err).__name__})") from None
    if not isinstance(text, str) or not text.strip():
        raise LlmError("the API returned an empty answer")
    return text.strip()


def write_diagnosis(conn, exception_id: str, use_llm: bool = True, simulate_failure: bool = False) -> dict:
    """Return a diagnosis that is guaranteed to match the database.

    result["source"] is "llm" only when the LLM answered AND its text passed the check;
    otherwise it is "template" and result["fallback_reason"] says why.
    """
    template = comms.diagnosis(conn, exception_id)
    facts = grounding.facts_for_exception(conn, exception_id)
    result = {
        "exception_id": exception_id, "text": template["text"], "source": "template", "model": None,
        "check": grounding.check_text(template["text"], facts), "fallback_reason": None,
        "rejected_text": None, "rejected_check": None,
    }
    if not use_llm:
        return result
    cfg = llm_config()
    if cfg is None:
        result["fallback_reason"] = "No LLM API key is configured on this deployment, so the template was used."
        return result
    try:
        if simulate_failure:
            raise LlmError("simulated API failure")
        answer = call_llm("Diagnosis to rewrite:\n" + template["text"], cfg)
    except LlmError as err:
        result["fallback_reason"] = f"The LLM call failed ({err}), so the template was used."
        return result
    verdict = grounding.check_text(answer, facts, draft=template["text"], forbid_new_number_words=True)
    if verdict.ok:
        result.update(text=answer, source="llm", model=cfg["model"], check=verdict)
    else:
        result.update(
            fallback_reason="The LLM answer did not match the database, so it was thrown away and the template was used.",
            rejected_text=answer, rejected_check=verdict,
        )
    return result
