from __future__ import annotations
 
import json
import logging
import os
import re
from typing import List, Optional, Tuple
 
from pydantic import BaseModel, Field, ValidationError, field_validator
 
logger = logging.getLogger(__name__)
 
try:
    import anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False
 
 
class Milestone(BaseModel):
    name: str = Field(..., min_length=1, description="Short milestone title")
    criteria: List[str] = Field(
        ..., min_length=1, description="Acceptance criteria that must all be met"
    )
    payout_amount: float = Field(..., gt=0, description="Payout amount for this milestone")
    currency: str = Field(default="INR", min_length=3, max_length=3)
 
    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str) -> str:
        return v.upper()
 
 
class ContractParseResult(BaseModel):
    contract_title: Optional[str] = None
    milestones: List[Milestone]
    source: str  # "llm" or "heuristic"
 
 
class ContractParserError(Exception):
    """Raised when a contract cannot be parsed into valid milestone data."""
 
 
_EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "contract_title": {"type": ["string", "null"]},
        "milestones": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "criteria": {"type": "array", "items": {"type": "string"}},
                    "payout_amount": {"type": "number"},
                    "currency": {"type": "string"},
                },
                "required": ["name", "criteria", "payout_amount"],
            },
        },
    },
    "required": ["milestones"],
}
 
_SYSTEM_PROMPT = (
    "You extract payment milestones from software or services contracts. "
    "Respond with ONLY a single JSON object matching this schema, no prose, "
    "no markdown fences:\n" + json.dumps(_EXTRACTION_SCHEMA)
)
 
_AMOUNT_PATTERN = re.compile(
    r"(?P<currency>INR|USD|Rs\.?|₹|\$)?\s?(?P<amount>[\d,]+(?:\.\d+)?)"
)
 
_PAYOUT_LINE_PATTERN = re.compile(
    r"(?im)^.*(?:payout|amount payable|milestone fee|price)[^\n]*\d[^\n]*$"
)
 
_MILESTONE_BLOCK_PATTERN = re.compile(
    r"Milestone\s*\d*\s*[:\-]\s*(?P<name>.+?)\n(?P<body>.*?)"
    r"(?=(?:Milestone\s*\d*\s*[:\-])|\Z)",
    re.IGNORECASE | re.DOTALL,
)
 
_CURRENCY_TOKEN_MAP = {"RS": "INR", "RS.": "INR", "₹": "INR", "$": "USD"}
 
 
class ContractParser:
    """Extracts structured milestone data from raw contract text."""
 
    def __init__(self, api_key: Optional[str] = None, model: str = "claude-sonnet-4-6") -> None:
        self._model = model
        self._client: Optional["anthropic.Anthropic"] = None
        key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY")
        if _ANTHROPIC_AVAILABLE and key:
            try:
                self._client = anthropic.Anthropic(api_key=key)
            except Exception as exc:
                logger.warning("Failed to initialize Anthropic client: %s", exc)
                self._client = None
 
    def parse(self, contract_text: str) -> ContractParseResult:
        """Parses raw contract text into a validated ContractParseResult."""
        if not contract_text or not contract_text.strip():
            raise ContractParserError("Contract text is empty.")
 
        if self._client is not None:
            try:
                return self._parse_with_llm(contract_text)
            except Exception as exc:
                logger.warning(
                    "LLM extraction failed, falling back to heuristic parser: %s", exc
                )
 
        return self._parse_heuristically(contract_text)
 
    def _parse_with_llm(self, contract_text: str) -> ContractParseResult:
        response = self._client.messages.create(
            model=self._model,
            max_tokens=2000,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": contract_text}],
        )
        text_blocks = [
            block.text for block in response.content if getattr(block, "type", None) == "text"
        ]
        raw = self._strip_code_fences("".join(text_blocks).strip())
 
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ContractParserError(f"LLM returned invalid JSON: {exc}") from exc
 
        try:
            milestones = [Milestone(**m) for m in payload.get("milestones", [])]
        except ValidationError as exc:
            raise ContractParserError(f"LLM output failed schema validation: {exc}") from exc
 
        if not milestones:
            raise ContractParserError("LLM extraction returned zero milestones.")
 
        return ContractParseResult(
            contract_title=payload.get("contract_title"),
            milestones=milestones,
            source="llm",
        )
 
    def _parse_heuristically(self, contract_text: str) -> ContractParseResult:
        milestones: List[Milestone] = []
 
        for match in _MILESTONE_BLOCK_PATTERN.finditer(contract_text):
            name = match.group("name").strip()
            body = match.group("body").strip()
 
            criteria = self._extract_criteria(body)
            amount, currency = self._extract_amount(body)
 
            if not criteria or amount is None:
                logger.debug("Skipping unparsable milestone block: %s", name)
                continue
 
            try:
                milestones.append(
                    Milestone(name=name, criteria=criteria, payout_amount=amount, currency=currency)
                )
            except ValidationError as exc:
                logger.debug("Milestone '%s' failed validation: %s", name, exc)
                continue
 
        if not milestones:
            raise ContractParserError(
                "No milestones could be extracted. Configure ANTHROPIC_API_KEY for "
                "richer extraction, or format the contract with 'Milestone N:' headers "
                "and bullet-point criteria."
            )
 
        return ContractParseResult(contract_title=None, milestones=milestones, source="heuristic")
 
    @staticmethod
    def _extract_criteria(body: str) -> List[str]:
        bullet_lines = re.findall(r"^\s*[-*•]\s*(.+)$", body, re.MULTILINE)
        if bullet_lines:
            return [line.strip() for line in bullet_lines if line.strip()]
 
        sentences = [s.strip() for s in re.split(r"[.\n]", body) if s.strip()]
        return sentences[:5]
 
    @staticmethod
    def _extract_amount(body: str) -> Tuple[Optional[float], str]:
        payout_line = _PAYOUT_LINE_PATTERN.search(body)
        search_scope = payout_line.group(0) if payout_line else body
 
        match = _AMOUNT_PATTERN.search(search_scope)
        if not match:
            return None, "INR"
 
        amount_str = match.group("amount").replace(",", "")
        try:
            amount = float(amount_str)
        except ValueError:
            return None, "INR"
 
        currency_token = (match.group("currency") or "INR").upper()
        currency = _CURRENCY_TOKEN_MAP.get(
            currency_token, currency_token if len(currency_token) == 3 else "INR"
        )
        return amount, currency
 
    @staticmethod
    def _strip_code_fences(text: str) -> str:
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()
 
