import json
import re
from dataclasses import asdict, dataclass

from services.ai_service import AIServiceError, generate_response


@dataclass
class IntentClassification:
    category: str
    is_medical: bool
    is_emergency: bool
    specialty: str
    urgency: str
    understood_concern: str
    missing_information: list[str]


_EMERGENCY_PATTERNS = (
    r"\b(chest pain|severe chest pressure|heart attack)\b",
    r"\b(can'?t breathe|difficulty breathing|shortness of breath|choking)\b",
    r"\b(stroke|face drooping|slurred speech)\b",
    r"\b(severe bleeding|uncontrolled bleeding)\b",
    r"\b(unconscious|fainting|not responsive)\b",
    r"\b(seizure|convulsion)\b",
    r"\b(suicidal|self[- ]?harm)\b",
)


def _deterministic_emergency(text: str) -> bool:
    normalized = text.lower()
    return any(re.search(pattern, normalized) for pattern in _EMERGENCY_PATTERNS)


def _parse_boolean(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes"}:
            return True
        if normalized in {"false", "0", "no"}:
            return False
    return default


def classify_fallback(text: str) -> IntentClassification:
    medical_words = (
        "pain", "fever", "feaver", "cough", "headache", "vomit", "nausea",
        "doctor", "symptom", "dizzy", "breathing", "blood", "injury",
        "chest", "sick", "medical", "medicine",
    )
    normalized = text.lower()
    is_medical = any(word in normalized for word in medical_words)
    is_emergency = _deterministic_emergency(normalized)

    specialty = "Emergency Medicine" if is_emergency else "General Medicine"
    return IntentClassification(
        category="medical" if is_medical else "non_medical",
        is_medical=is_medical,
        is_emergency=is_emergency,
        specialty=specialty,
        urgency="emergency" if is_emergency else "routine",
        understood_concern=text[:500],
        missing_information=[],
    )


async def classify_intent(symptoms: str, duration: str) -> IntentClassification:
    fallback = classify_fallback(f"{symptoms} {duration}")
    system_prompt = (
        "You are a medical request classifier for a healthcare assistant. "
        "Return only valid JSON. You must not diagnose, prescribe medicine, or "
        "invent emergency status. Use emergency=true only for symptoms requiring "
        "immediate emergency care. Return exactly these keys: category "
        "(medical, non_medical, or needs_clarification), is_medical (boolean), "
        "is_emergency (boolean), specialty (string), urgency "
        "(emergency, urgent, or routine), understood_concern (string), "
        "missing_information (array of strings)."
    )
    user_message = (
        f"Symptoms: {symptoms}\nDuration: {duration}\n"
        "Also identify the most relevant medical specialty."
    )

    try:
        raw = await generate_response(system_prompt, user_message)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Ollama classification was not a JSON object")
        category = str(data.get("category", "needs_clarification"))
        if category not in {"medical", "non_medical", "needs_clarification"}:
            category = "needs_clarification"
        is_emergency = _parse_boolean(data.get("is_emergency"))
        if _deterministic_emergency(f"{symptoms} {duration}"):
            is_emergency = True

        is_medical = (
            _parse_boolean(data.get("is_medical"))
            or category == "medical"
            or fallback.is_medical
        )
        if is_emergency:
            is_medical = True
            category = "medical"
        if is_medical:
            category = "medical"

        specialty = str(data.get("specialty", "General Medicine")).strip()
        urgency = str(data.get("urgency", "routine"))
        if urgency not in {"emergency", "urgent", "routine"}:
            urgency = "emergency" if is_emergency else "routine"

        missing = data.get("missing_information", [])
        if not isinstance(missing, list):
            missing = []

        return IntentClassification(
            category=category,
            is_medical=is_medical,
            is_emergency=is_emergency,
            specialty="Emergency Medicine" if is_emergency else specialty,
            urgency="emergency" if is_emergency else urgency,
            understood_concern=str(data.get("understood_concern", symptoms))[:500],
            missing_information=[str(item) for item in missing[:10]],
        )
    except (AIServiceError, json.JSONDecodeError, ValueError, TypeError):
        return fallback