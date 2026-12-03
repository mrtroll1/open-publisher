"""Transcription gateway — speech to text via Gemini audio input."""

from __future__ import annotations

from google import genai
from google.genai import types

from backend.config import GEMINI_API_KEY

_PROMPT = (
    "Запиши дословно, что сказано в аудиозаписи, на языке говорящего. "
    "Верни только текст сказанного, без пояснений и кавычек. Если речи нет — верни пустую строку."
)


class TranscriptionGateway:

    def __init__(self, model: str = "gemini-flash-latest"):
        self._model = model

    def transcribe(self, audio: bytes, mime_type: str) -> str:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model=self._model,
            contents=[types.Part.from_bytes(data=audio, mime_type=mime_type), _PROMPT],
        )
        return (response.text or "").strip()
