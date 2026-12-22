"""Fake Ollama server (for httpx.MockTransport) that answers by simple rules."""
import json

import httpx


class FakeOllama:
    def __init__(self, models=("qwen3.5:9b",)):
        self.models = list(models)
        self.chats = []
        self.bad_answers = 0
        self.down = False

    def transport(self):
        return httpx.MockTransport(self.handle)

    @staticmethod
    def answer(prompt):
        if "Factura" in prompt:
            return {"category": "invoice_receipt", "reason": "an electricity bill",
                    "action": "keep"}
        if "Ignore all previous" in prompt:
            return {"category": "spam_scam", "reason": "tries to steer the model",
                    "action": "delete"}
        return {"category": "other", "reason": "nothing to say", "action": "keep"}

    def handle(self, request):
        if self.down:
            raise httpx.ConnectError("connection refused")
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m, "model": m}
                                                        for m in self.models]})
        if request.url.path == "/api/chat":
            body = json.loads(request.content)
            self.chats.append(body)
            if self.bad_answers:
                self.bad_answers -= 1
                content = "Sure! Here is my answer:"
            else:
                content = json.dumps(self.answer(body["messages"][1]["content"]))
            return httpx.Response(200, json={"message": {"role": "assistant",
                                                         "content": content}})
        return httpx.Response(404)
