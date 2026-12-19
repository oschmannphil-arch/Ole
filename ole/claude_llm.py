"""Claude Haiku als Alternative zu Gemini: günstig (Stufe "low") und mit Live-Websuche für den Faktencheck.

Wird automatisch verwendet, sobald das Secret ANTHROPIC_API_KEY gesetzt ist (siehe main.py).
"""

from __future__ import annotations

import json

import anthropic

from .analyze import (
    Analyse,
    Antwort,
    QuotaExhausted,
    analysis_system,
    faktencheck_prompt,
    finish_analysis,
    fixed_names,
    map_results,
    render_items,
    system_prompt,
    with_faktencheck,
)
from .sources import Item

DEFAULT_MODEL = "claude-haiku-5-5"


def strict_schema(model_cls) -> dict:
    """Pydantic-Schema in die Form bringen, die Structured Outputs verlangt:
    Verweise auflösen, alle Felder Pflicht, keine zusätzlichen Felder."""
    schema = model_cls.model_json_schema()
    defs = schema.pop("$defs", {})

    def fix(node):
        if isinstance(node, list):
            return [fix(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return fix(dict(defs[node["$ref"].split("/")[-1]]))
        out = {k: fix(v) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return fix(schema)


def _text(response) -> str:
    return "".join(b.text for b in response.content if b.type == "text")


class ClaudeAnalyzer:
    provider = "claude"
    pause_seconds = 0

    def __init__(self, cfg: dict, client=None):
        ccfg = cfg.get("claude", {})
        self.cfg = cfg
        self.model = ccfg.get("model", DEFAULT_MODEL)
        self.effort = ccfg.get("effort", "low")
        self.web_search = ccfg.get("web_search", True)
        self.max_searches = ccfg.get("web_search_max_uses", 2)
        self.client = client or anthropic.Anthropic()  # liest ANTHROPIC_API_KEY

    def _create(self, **kwargs):
        try:
            return self.client.messages.create(model=self.model, **kwargs)
        except anthropic.RateLimitError as exc:  # SDK hat schon selbst wiederholt
            raise QuotaExhausted(f"Claude-Limit erreicht: {exc}") from exc
        except anthropic.BadRequestError as exc:
            if "credit" in str(exc).lower() or "billing" in str(exc).lower():
                raise QuotaExhausted(f"Claude-Guthaben aufgebraucht: {exc}") from exc
            raise

    def _json(self, contents: str, system: str, schema_cls, max_tokens: int = 16000) -> dict:
        response = self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": contents}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": strict_schema(schema_cls)}},
        )
        if response.stop_reason == "refusal":
            return {}
        if response.stop_reason == "max_tokens":
            raise ValueError("Antwort zu lang (max_tokens) – kleinere Stapel verwenden")
        return json.loads(_text(response) or "{}")

    def analyze(self, items: list[Item]) -> list[dict]:
        data = self._json(render_items(items), system_prompt(self.cfg["sectors"], fixed_names(self.cfg)), Antwort)
        return map_results(json.dumps(data), items, self.cfg, self.model)

    def faktencheck(self, firma: str, ticker: str | None) -> tuple[str, list[dict], str]:
        """Live-Recherche mit der Websuche von Claude."""
        if not self.web_search:
            return "", [], "Websuche ausgeschaltet"
        messages = [{"role": "user", "content": faktencheck_prompt(firma, ticker)}]
        tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": self.max_searches}]
        try:
            for _ in range(3):  # pause_turn: Server-Tool hat pausiert, einfach fortsetzen
                response = self._create(max_tokens=8000, messages=messages, tools=tools,
                                        output_config={"effort": self.effort})
                if response.stop_reason != "pause_turn":
                    break
                messages.append({"role": "assistant", "content": response.content})
        except QuotaExhausted:
            raise
        except anthropic.APIError as exc:
            return "", [], f"Websuche fehlgeschlagen: {str(exc)[:150]}"
        if response.stop_reason == "refusal":
            return "", [], "Anfrage abgelehnt"
        quellen, seen = [], set()
        for block in response.content:
            for c in getattr(block, "citations", None) or []:
                url = getattr(c, "url", None)
                if url and url not in seen:
                    seen.add(url)
                    quellen.append({"url": url, "titel": getattr(c, "title", None) or url})
        return _text(response), quellen, ""

    def analyze_company(self, context: dict) -> dict:
        firma = (context.get("firma") or {}).get("firma", "")
        text, quellen, fehler = self.faktencheck(firma, (context.get("kurse") or {}).get("eigener_ticker"))
        ctx = with_faktencheck(context, text, quellen, fehler)
        data = finish_analysis(self._json(json.dumps(ctx, ensure_ascii=False, default=str), analysis_system(), Analyse))
        return dict(data, faktencheck=text.strip(), web_quellen=quellen[:8], websuche_fehler=fehler)
