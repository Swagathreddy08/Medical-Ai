import json
import os

import httpx


OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:0.8b")
OLLAMA_TIMEOUT_SECONDS = 60.0


class AIServiceError(RuntimeError):
    """Raised when Ollama cannot provide a usable response."""


def _extract_assistant_content(response_data: object) -> str:
    if not isinstance(response_data, dict):
        raise AIServiceError("Ollama returned an invalid response.")

    message = response_data.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise AIServiceError("Ollama response did not contain an assistant message.")

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise AIServiceError("Ollama returned empty or invalid assistant content.")

    return content.strip()


async def generate_response(system_prompt: str, user_message: str) -> str:
    if not system_prompt.strip():
        raise ValueError("system_prompt must not be empty.")
    if not user_message.strip():
        raise ValueError("user_message must not be empty.")

    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ],
        "stream": False,
        "think": False,
    }

    try:
        async with httpx.AsyncClient(timeout=OLLAMA_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{OLLAMA_BASE_URL}/api/chat",
                json=payload,
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise AIServiceError(
            f"Ollama returned HTTP {exc.response.status_code}."
        ) from exc
    except httpx.RequestError as exc:
        raise AIServiceError("Could not communicate with Ollama.") from exc

    try:
        response_data = response.json()
    except json.JSONDecodeError as exc:
        raise AIServiceError("Ollama returned invalid JSON.") from exc

    return _extract_assistant_content(response_data)
