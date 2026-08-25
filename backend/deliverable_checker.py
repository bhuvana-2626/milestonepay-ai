from __future__ import annotations
 
import json
import logging
import os
import re
from typing import List, Optional
from urllib.parse import urlparse
 
from pydantic import BaseModel, ValidationError
 
logger = logging.getLogger(__name__)
 
try:
    import anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False
 
try:
    import requests
    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False
 
 
class DeliverableCheckerError(Exception):
    """Raised when a deliverable cannot be fetched or evaluated."""
 
 
class CriterionResult(BaseModel):
    criterion: str
    satisfied: bool
    reasoning: str
 
 
class DeliverableCheckResult(BaseModel):
    verified: bool
    criteria_results: List[CriterionResult]
    source: str  # "llm" or "heuristic"
    summary: str
 
 
_SYSTEM_PROMPT = (
    "You are a strict deliverable auditor. Given a deliverable and a list of "
    "acceptance criteria, evaluate each criterion independently and skeptically. "
    "Respond with ONLY a JSON object of the form:\n"
    '{"results": [{"criterion": "...", "satisfied": true, "reasoning": "..."}], '
    '"summary": "..."}\n'
    "Do not include markdown fences or any prose outside the JSON."
)
 
 
def _looks_like_url(value: str) -> bool:
    try:
        parsed = urlparse(value.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except ValueError:
        return False
 
 
class DeliverableChecker:
    """Checks a deliverable against a set of acceptance criteria."""
 
    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "claude-sonnet-4-6",
        request_timeout_seconds: int = 15,
    ) -> None:
        self._model = model
        self._timeout = request_timeout_seconds
        self._client: Optional["anthropic.Anthropic"] = None
        key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        if _ANTHROPIC_AVAILABLE and key:
            try:
                self._client = anthropic.Anthropic(api_key=key)
            except Exception as exc:
                logger.warning("Failed to initialize Anthropic client: %s", exc)
                self._client = None
 
    def check(self, deliverable: str, criteria: List[str]) -> DeliverableCheckResult:
        """
        Evaluates a deliverable (raw text, code, or a fetchable URL) against
        the given acceptance criteria. Returns a DeliverableCheckResult whose
        `verified` field is True only if every criterion is satisfied.
        """
        if not deliverable or not deliverable.strip():
            raise DeliverableCheckerError("Deliverable content/URL is empty.")
        if not criteria:
            raise DeliverableCheckerError("No acceptance criteria supplied.")
 
        content = self._resolve_content(deliverable)
 
        if self._client is not None:
            try:
                return self._check_with_llm(content, criteria)
            except Exception as exc:
                logger.warning(
                    "LLM verification failed, falling back to heuristic checker: %s", exc
                )
 
        return self._check_heuristically(content, criteria)
 
    def _resolve_content(self, deliverable: str) -> str:
        if _looks_like_url(deliverable):
            return self._fetch_url(deliverable)
        return deliverable
 
    def _fetch_url(self, url: str) -> str:
        if not _REQUESTS_AVAILABLE:
            raise DeliverableCheckerError(
                "Deliverable is a URL but the 'requests' package is not installed."
            )
        try:
            response = requests.get(url, timeout=self._timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise DeliverableCheckerError(
                f"Failed to fetch deliverable URL '{url}': {exc}"
            ) from exc
 
        return response.text
 
    def _check_with_llm(self, content: str, criteria: List[str]) -> DeliverableCheckResult:
        user_message = (
            "Acceptance criteria:\n"
            + "\n".join(f"- {c}" for c in criteria)
            + "\n\nDeliverable:\n"
            + content[:20000]
        )
 
        response = self._client.messages.create(
            model=self._model,
            max_tokens=2000,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_message}],
        )
        text_blocks = [
            block.text for block in response.content if getattr(block, "type", None) == "text"
        ]
        raw = self._strip_code_fences("".join(text_blocks).strip())
 
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DeliverableCheckerError(f"LLM returned invalid JSON: {exc}") from exc
 
        try:
            results = [CriterionResult(**r) for r in payload.get("results", [])]
        except ValidationError as exc:
            raise DeliverableCheckerError(f"LLM output failed schema validation: {exc}") from exc
 
        if len(results) != len(criteria):
            raise DeliverableCheckerError(
                f"LLM returned {len(results)} results for {len(criteria)} criteria."
            )
 
        verified = all(r.satisfied for r in results)
        summary = payload.get("summary", "")
 
        return DeliverableCheckResult(
            verified=verified, criteria_results=results, source="llm", summary=summary
        )
 
    def _check_heuristically(
        self, content: str, criteria: List[str]
    ) -> DeliverableCheckResult:
        normalized_content = content.lower()
        results: List[CriterionResult] = []
 
        for criterion in criteria:
            keywords = self._extract_keywords(criterion)
            matched = [kw for kw in keywords if kw in normalized_content]
            satisfied = bool(keywords) and (len(matched) / len(keywords)) >= 0.6
 
            reasoning = (
                f"Matched {len(matched)}/{len(keywords)} key terms "
                f"({', '.join(matched) if matched else 'none'}) from the criterion "
                "against the deliverable content."
            )
            results.append(
                CriterionResult(criterion=criterion, satisfied=satisfied, reasoning=reasoning)
            )
 
        verified = all(r.satisfied for r in results)
        satisfied_count = sum(r.satisfied for r in results)
        summary = (
            f"Heuristic keyword-overlap check: {satisfied_count}/{len(results)} criteria "
            "satisfied. Configure ANTHROPIC_API_KEY for semantic verification."
        )
 
        return DeliverableCheckResult(
            verified=verified, criteria_results=results, source="heuristic", summary=summary
        )
 
    @staticmethod
    def _extract_keywords(criterion: str) -> List[str]:
        stopwords = {
            "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with",
            "is", "are", "be", "must", "should", "that", "this", "it", "as", "at",
        }
        tokens = re.findall(r"[a-zA-Z0-9_]+", criterion.lower())
        return [t for t in tokens if t not in stopwords and len(t) > 2]
 
    @staticmethod
    def _strip_code_fences(text: str) -> str:
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()
 
