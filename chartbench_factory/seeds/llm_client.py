from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib import request

from .prompt_builder import PromptBuilder


DEFAULT_SYSTEM_PROMPT = (
    "You are helping construct benchmark artifacts. "
    "Return exactly one valid JSON object with no markdown fences and no extra explanation."
)


@dataclass(slots=True)
class OpenAICompatibleLLMConfig:
    api_key: str
    base_url: str
    model: str
    max_tokens: int = 4096
    temperature: float = 0.2
    top_p: float = 0.95
    n: int = 1
    stop: list[str] = field(default_factory=list)
    timeout_s: int = 120
    request_path: str = "/chat/completions"
    system_prompt: str = DEFAULT_SYSTEM_PROMPT


@dataclass(slots=True)
class LLMRunResult:
    seed_id: str
    prompt_path: str
    response_path: str
    mode: str


def load_llm_config(path: str | Path) -> OpenAICompatibleLLMConfig:
    with Path(path).open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return OpenAICompatibleLLMConfig(
        api_key=payload["api_key"],
        base_url=payload["base_url"],
        model=payload["model"],
        max_tokens=int(payload.get("max_tokens", 4096)),
        temperature=float(payload.get("temperature", 0.2)),
        top_p=float(payload.get("top_p", 0.95)),
        n=int(payload.get("n", 1)),
        stop=list(payload.get("stop", [])),
        timeout_s=int(payload.get("timeout_s", 120)),
        request_path=payload.get("request_path", "/chat/completions"),
        system_prompt=payload.get("system_prompt", DEFAULT_SYSTEM_PROMPT),
    )


class OpenAICompatibleLLMClient:
    def __init__(self, config: OpenAICompatibleLLMConfig):
        self.config = config
        self.last_raw_content = ""
        self.last_response_document: dict[str, Any] | None = None

    def complete_json(self, prompt: str) -> dict[str, Any]:
        endpoint = f"{self.config.base_url.rstrip('/')}{self.config.request_path}"
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": self.config.system_prompt},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
            "n": self.config.n,
        }
        if self.config.stop:
            payload["stop"] = self.config.stop

        response_document = self._post_json(endpoint, payload)
        self.last_response_document = response_document
        content = self._extract_content(response_document)
        self.last_raw_content = content
        try:
            return self._parse_json_content(content)
        except json.JSONDecodeError as exc:
            preview = content[:240].replace("\n", "\\n")
            raise ValueError(
                f"LLM response did not contain valid JSON content. Preview: {preview}"
            ) from exc

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "InteractiveChartBench/1.0",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=self.config.timeout_s) as response:
            raw_body = response.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw_body)
            except json.JSONDecodeError as exc:
                preview = raw_body[:240].replace("\n", "\\n")
                content_type = response.headers.get("Content-Type", "")
                raise ValueError(
                    f"LLM API response was not valid JSON. "
                    f"status={response.status}, content_type={content_type}, preview={preview}"
                ) from exc

    def _extract_content(self, response_document: dict[str, Any]) -> str:
        choices = response_document.get("choices", [])
        if not choices:
            raise ValueError("LLM response did not contain choices.")
        message = choices[0].get("message", {})
        content = message.get("content", "")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            text_parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text_parts.append(str(item.get("text", "")))
            joined = "".join(text_parts).strip()
            if joined:
                return joined
        raise ValueError("LLM response content format is unsupported.")

    def _parse_json_content(self, content: str) -> dict[str, Any]:
        stripped = content.strip()
        if not stripped:
            raise json.JSONDecodeError("Empty content", stripped, 0)

        direct_candidate = self._extract_json_candidate(stripped)
        if direct_candidate is None:
            raise json.JSONDecodeError("No JSON object found", stripped, 0)
        document = json.loads(direct_candidate)
        if not isinstance(document, dict):
            raise json.JSONDecodeError("Top-level JSON must be an object", direct_candidate, 0)
        return document

    def _extract_json_candidate(self, text: str) -> str | None:
        fenced_match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
        if fenced_match:
            fenced_candidate = fenced_match.group(1).strip()
            if fenced_candidate.startswith("{") and fenced_candidate.endswith("}"):
                return fenced_candidate

        if text.startswith("{") and text.endswith("}"):
            return text

        start = text.find("{")
        if start == -1:
            return None

        depth = 0
        in_string = False
        escape = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                continue

            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        return None


class LLMRunner:
    def __init__(
        self,
        repo_root: str | Path,
        config_path: str | Path,
        *,
        client: OpenAICompatibleLLMClient | None = None,
    ):
        self.repo_root = Path(repo_root)
        self.prompt_builder = PromptBuilder(repo_root=self.repo_root)
        self.client = client or OpenAICompatibleLLMClient(load_llm_config(config_path))

    def run_latent_spec(self, seed_id: str) -> LLMRunResult:
        prompt_path = self.prompt_builder.build_latent_spec_prompt(seed_id)
        prompt_text = Path(prompt_path).read_text(encoding="utf-8")
        try:
            response_document = self.client.complete_json(prompt_text)
        except ValueError:
            self._write_raw_failure(
                self.repo_root / "artifacts" / "seeds" / seed_id / "llm" / "latent_spec_response.raw.txt"
            )
            raise
        response_path = self.prompt_builder.save_latent_spec_response(seed_id, response_document)
        return LLMRunResult(
            seed_id=seed_id,
            prompt_path=str(prompt_path),
            response_path=str(response_path),
            mode="latent_spec",
        )

    def run_reference_config(self, seed_id: str) -> LLMRunResult:
        prompt_path = self.prompt_builder.build_reference_config_prompt(seed_id)
        prompt_text = Path(prompt_path).read_text(encoding="utf-8")
        try:
            response_document = self.client.complete_json(prompt_text)
        except ValueError:
            self._write_raw_failure(
                self.repo_root
                / "artifacts"
                / "canonical"
                / seed_id
                / "reference_config_response.raw.txt"
            )
            raise
        response_dir = self.repo_root / "artifacts" / "benchmark" / "canonical" / seed_id
        response_dir.mkdir(parents=True, exist_ok=True)
        response_path = response_dir / "reference_config.draft.json"
        response_path.write_text(
            json.dumps(response_document, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return LLMRunResult(
            seed_id=seed_id,
            prompt_path=str(prompt_path),
            response_path=str(response_path),
            mode="reference_config",
        )

    def describe(self) -> dict[str, Any]:
        return asdict(self.client.config)

    def _write_raw_failure(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw_content = self.client.last_raw_content or ""
        if self.client.last_response_document and not raw_content:
            raw_content = json.dumps(self.client.last_response_document, ensure_ascii=False, indent=2)
        path.write_text(raw_content, encoding="utf-8")
