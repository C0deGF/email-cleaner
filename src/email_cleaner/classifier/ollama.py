"""Client for the local Ollama server. Nothing in here leaves this computer."""
import json

import httpx

from ..errors import UserError

ENDPOINT = "http://localhost:11434"
MODEL = "qwen3.5:9b"
# More context pushes part of the model off an 8 GB GPU; a prompt needs ~1,500 tokens.
CONTEXT = 4096


class BadAnswer(Exception):
    """The model replied with something that is not the JSON we asked for."""


class Ollama:
    def __init__(self, model: str = MODEL, endpoint: str = ENDPOINT,
                 transport: httpx.BaseTransport | None = None):
        self.model, self.endpoint = model, endpoint
        # Loading the model into the GPU can take a couple of minutes the first time.
        self.http = httpx.Client(base_url=endpoint, timeout=300, transport=transport)

    def check(self) -> None:
        """Fail early, with a clear message, if Ollama is not running or lacks the model."""
        try:
            response = self.http.get("/api/tags")
            installed = response.json().get("models", [])
        except (httpx.HTTPError, ValueError, AttributeError):
            raise UserError(f"Ollama is not running at {self.endpoint}. Open the Ollama app "
                            "(or run: ollama serve) and try again.") from None
        names = {m.get(key) for m in installed for key in ("name", "model")}
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if wanted not in names:
            raise UserError(f"The model {self.model} is not installed. Run: "
                            f"ollama pull {self.model}")

    def chat(self, system: str, user: str, schema: dict) -> dict:
        """One question, answered as JSON that follows schema."""
        try:
            response = self.http.post("/api/chat", json={
                "model": self.model, "stream": False, "think": False, "format": schema,
                "keep_alive": "10m",
                "options": {"temperature": 0, "num_ctx": CONTEXT},
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]})
        except httpx.TransportError as e:
            raise UserError(f"Ollama stopped answering ({e}). What is classified is saved: "
                            "run again to continue.") from None
        if response.status_code != 200:
            raise UserError(f"Ollama error {response.status_code}: {response.text[:200]}")
        try:
            answer = json.loads(response.json()["message"]["content"])
        except (ValueError, KeyError, TypeError):
            raise BadAnswer from None
        if not isinstance(answer, dict):
            raise BadAnswer
        return answer

    def close(self) -> None:
        self.http.close()
