"""Asks a free AI model. Tries each service in turn, and moves on when one is full, broken or gone."""

import json
import os
import time

import httpx

# From first choice to last.
SERVICES = [
    {
        "name": "Groq",
        "key": "GROQ_API_KEY",
        "url": "https://api.groq.com/openai/v1",
        "models": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
    },
    {
        "name": "OpenRouter",
        "key": "OPENROUTER_API_KEY",
        "url": "https://openrouter.ai/api/v1",
        "models": ["openrouter/free"],
    },
    {
        # Last, because NVIDIA gives this free access for trying things out, not for daily use.
        "name": "NVIDIA",
        "key": "NVIDIA_API_KEY",
        "url": "https://integrate.api.nvidia.com/v1",
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
    },
]

# In tokens, thinking included. A model can think in circles, and Groq counts this in its limit per minute.
LONGEST_ANSWER = 8000
SHORTEST_ANSWER = 1500
GROQ_ANSWER = 4000
MINUTE = 7800  # Groq's free limit is 8,000 a minute
LETTERS = 3.3  # in one token of code, about
LONGEST_WAIT = 65  # seconds
MOST_WAITS = 3
ABOUT_THE_QUESTION = {400, 413, 422}  # too long, or the answer was not good JSON


def longest_answer(service: dict, asked: int) -> int:
    if service["name"] != "Groq":
        return LONGEST_ANSWER
    # Groq counts the longest allowed answer too, and refuses a question that goes over its minute.
    return max(SHORTEST_ANSWER, min(GROQ_ANSWER, MINUTE - asked))


class NoModel(Exception):
    """No AI service could answer."""


class NoAnswer(NoModel):
    """No service could answer this question, but there are services left for the next one."""

    def __init__(self, later: bool):
        super().__init__()
        self.later = later  # a service was full or down, so it is worth asking again another day


class Gone(Exception):
    """A service has stopped offering a model."""


class AI:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        # A model on this computer can need many minutes for one answer.
        self.client = httpx.Client(timeout=3600 if "LOCAL_AI_URL" in os.environ else 240, transport=transport)
        self.used: str | None = None
        # Each model has its own free limit, so a service is asked again with its next model.
        self.services = [
            {"name": s["name"], "url": s["url"], "token": token, "wanted": model}
            for s in SERVICES
            if (token := os.environ.pop(s["key"], ""))
            for model in s["models"]
        ]
        if local := os.environ.get("LOCAL_AI_URL"):  # such as Ollama: http://127.0.0.1:11434/v1
            self.services.append({"name": "Local model", "url": local, "wanted": "", "token": "local"})

    def request(self, service: dict, method: str, path: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {service['token']}"}
        for _ in range(MOST_WAITS):
            response = self.client.request(method, service["url"] + path, headers=headers, **kwargs)
            wait = response.headers.get("retry-after", "")
            if response.status_code != 429 or not wait.isdigit() or int(wait) > LONGEST_WAIT:
                break  # a full minute is soon over, a full day is not
            time.sleep(int(wait) + 1)
        response.raise_for_status()
        return response.json()

    def model(self, service: dict) -> str:
        if "model" not in service:
            offered = [m["id"] for m in self.request(service, "GET", "/models")["data"]]
            wanted = [service["wanted"]] if service["wanted"] in offered else []
            if not (wanted or (not service["wanted"] and offered)):
                raise Gone("this model is not offered any more")
            service["model"] = (wanted or offered)[0]
        return service["model"]

    def ask(self, instructions: str, question: str) -> dict:
        """Return the model's answer, which must be one JSON object."""
        asked = int((len(instructions) + len(question)) / LETTERS)
        busy = False
        for service in list(self.services):
            try:
                body = {
                    "model": self.model(service),
                    "temperature": 0,
                    "max_tokens": longest_answer(service, asked),
                    "messages": [
                        {"role": "system", "content": instructions},
                        {"role": "user", "content": question},
                    ],
                    "response_format": {"type": "json_object"},
                }
                try:
                    answer = self.request(service, "POST", "/chat/completions", json=body)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code != 400:
                        raise
                    # Some models can't keep to pure JSON. Without that rule, the JSON is cut out below.
                    del body["response_format"]
                    answer = self.request(service, "POST", "/chat/completions", json=body)
                text = answer["choices"][0]["message"]["content"] or ""
                result = json.loads(text[text.index("{") : text.rindex("}") + 1])
                self.used = f"{service['name']}, {body['model']}"
                return result
            except Gone:
                self.services.remove(service)
            except httpx.HTTPError as error:
                status = getattr(getattr(error, "response", None), "status_code", None)
                print(f"{service['name']}: {status or type(error).__name__}")
                if status in ABOUT_THE_QUESTION:
                    continue
                busy = True
                service["failed"] = service.get("failed", 0) + 1
                lasting = status and status < 500  # full, or a wrong key
                if lasting or service["failed"] > 1:
                    self.services.remove(service)  # don't ask it again in this run
            except (ValueError, KeyError, IndexError, TypeError):
                print(f"{service['name']}: not a complete answer")
                continue  # an answer that can't be read: the next service gets the question
        raise NoAnswer(busy) if self.services else NoModel
