"""Unified OpenAI-Compatible (+ Anthropic) LLM adapter for PinBridge-EDA.

Supports seamless 1-flag switching across 10+ LLM providers (DeepSeek, Qwen,
GLM, Kimi, Doubao, MiniMax, OpenAI/GPT, Claude, Gemini, Ollama/local) plus
a deterministic offline `mock` mode for CI verification without API keys.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
import urllib.error
import urllib.request


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    display_name: str
    default_base_url: str
    default_model: str
    env_key: str
    protocol: str = "openai"  # "openai" | "anthropic" | "mock"
    requires_api_key: bool = True


PROVIDER_REGISTRY: dict[str, ProviderSpec] = {
    "deepseek": ProviderSpec(
        name="deepseek",
        display_name="DeepSeek",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        env_key="DEEPSEEK_API_KEY",
    ),
    "qwen": ProviderSpec(
        name="qwen",
        display_name="Qwen (Alibaba DashScope)",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        env_key="DASHSCOPE_API_KEY",
    ),
    "glm": ProviderSpec(
        name="glm",
        display_name="Zhipu GLM",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-plus",
        env_key="ZHIPUAI_API_KEY",
    ),
    "kimi": ProviderSpec(
        name="kimi",
        display_name="Moonshot Kimi",
        default_base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        env_key="MOONSHOT_API_KEY",
    ),
    "doubao": ProviderSpec(
        name="doubao",
        display_name="Volcengine Doubao",
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-pro-32k",
        env_key="ARK_API_KEY",
    ),
    "minimax": ProviderSpec(
        name="minimax",
        display_name="MiniMax",
        default_base_url="https://api.minimax.chat/v1",
        default_model="MiniMax-Text-01",
        env_key="MINIMAX_API_KEY",
    ),
    "openai": ProviderSpec(
        name="openai",
        display_name="OpenAI (GPT)",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o",
        env_key="OPENAI_API_KEY",
    ),
    "claude": ProviderSpec(
        name="claude",
        display_name="Anthropic Claude",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-3-7-sonnet-latest",
        env_key="ANTHROPIC_API_KEY",
        protocol="anthropic",
    ),
    "gemini": ProviderSpec(
        name="gemini",
        display_name="Google Gemini (OpenAI-Compat)",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        env_key="GEMINI_API_KEY",
    ),
    "ollama": ProviderSpec(
        name="ollama",
        display_name="Ollama Local",
        default_base_url="http://localhost:11434/v1",
        default_model="qwen2.5-coder:7b",
        env_key="OLLAMA_API_KEY",
        requires_api_key=False,
    ),
    "custom": ProviderSpec(
        name="custom",
        display_name="Custom OpenAI-Compatible Endpoint",
        default_base_url="http://localhost:8000/v1",
        default_model="default",
        env_key="PINBRIDGE_LLM_API_KEY",
        requires_api_key=False,
    ),
    "mock": ProviderSpec(
        name="mock",
        display_name="PinBridge Deterministic Mock",
        default_base_url="mock://local",
        default_model="pinbridge-mock-v1",
        env_key="PINBRIDGE_MOCK_KEY",
        protocol="mock",
        requires_api_key=False,
    ),
}


@dataclass
class LlmResponse:
    provider: str
    model: str
    content: str
    latency_ms: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


class LlmAdapterError(RuntimeError):
    """Raised when an LLM request fails or configuration is invalid."""


def list_providers() -> list[dict[str, str]]:
    """Return metadata for all supported providers plus API key availability."""
    rows: list[dict[str, str]] = []
    for spec in PROVIDER_REGISTRY.values():
        key_present = bool(os.environ.get(spec.env_key)) or not spec.requires_api_key
        rows.append(
            {
                "name": spec.name,
                "display_name": spec.display_name,
                "default_model": spec.default_model,
                "env_key": spec.env_key,
                "protocol": spec.protocol,
                "configured": "yes" if key_present else "no",
            }
        )
    return rows


class LlmClient:
    """Unified multi-vendor LLM client using standard library HTTP requests."""

    def __init__(
        self,
        provider: str = "deepseek",
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        key = provider.strip().lower()
        if key not in PROVIDER_REGISTRY:
            raise LlmAdapterError(
                f"Unknown provider '{provider}'. Supported: {', '.join(PROVIDER_REGISTRY)}"
            )
        self.spec = PROVIDER_REGISTRY[key]
        self.provider = key
        self.model = model or os.environ.get("PINBRIDGE_LLM_MODEL") or self.spec.default_model
        self.base_url = (
            base_url
            or os.environ.get("PINBRIDGE_LLM_BASE_URL")
            or self.spec.default_base_url
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.environ.get("PINBRIDGE_LLM_API_KEY")
            or os.environ.get(self.spec.env_key)
            or ("ollama" if key == "ollama" else "")
        )
        self.timeout = timeout

        # If a custom OpenAI-compatible proxy URL is provided for Claude, switch to openai protocol
        if key == "claude" and base_url and "anthropic.com" not in base_url:
            self.protocol = "openai"
        else:
            self.protocol = self.spec.protocol

    def is_configured(self) -> bool:
        if not self.spec.requires_api_key:
            return True
        return bool(self.api_key.strip())

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 2048,
    ) -> LlmResponse:
        t0 = time.perf_counter()
        if self.protocol == "mock":
            content = self._mock_reply(messages)
            return LlmResponse(
                provider=self.provider,
                model=self.model,
                content=content,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_tokens=sum(len(m.get("content", "")) // 4 for m in messages),
                completion_tokens=len(content) // 4,
                total_tokens=sum(len(m.get("content", "")) // 4 for m in messages) + len(content) // 4,
            )

        if self.spec.requires_api_key and not self.api_key:
            raise LlmAdapterError(
                f"Missing API key for provider '{self.provider}'. "
                f"Set environment variable {self.spec.env_key} or pass api_key."
            )

        if self.protocol == "anthropic":
            return self._chat_anthropic(messages, temperature, max_tokens, t0)
        return self._chat_openai_compat(messages, temperature, max_tokens, t0)

    def _chat_openai_compat(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        t0: float,
    ) -> LlmResponse:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        data = self._http_post_json(url, payload, headers)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmAdapterError(f"Unexpected OpenAI-compat response: {data}") from exc

        usage = data.get("usage") or {}
        return LlmResponse(
            provider=self.provider,
            model=data.get("model", self.model),
            content=content,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            total_tokens=int(usage.get("total_tokens", 0)),
            raw=data,
        )

    def _chat_anthropic(
        self,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        t0: float,
    ) -> LlmResponse:
        url = f"{self.base_url}/messages"
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        non_system = [
            {"role": m["role"], "content": m["content"]}
            for m in messages
            if m.get("role") in ("user", "assistant")
        ]
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": non_system,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)

        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        data = self._http_post_json(url, payload, headers)
        try:
            blocks = data["content"]
            content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        except (KeyError, TypeError) as exc:
            raise LlmAdapterError(f"Unexpected Anthropic response: {data}") from exc

        usage = data.get("usage") or {}
        pt = int(usage.get("input_tokens", 0))
        ct = int(usage.get("output_tokens", 0))
        return LlmResponse(
            provider=self.provider,
            model=data.get("model", self.model),
            content=content,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=pt + ct,
            raw=data,
        )

    def _http_post_json(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw_text = resp.read().decode("utf-8")
                return json.loads(raw_text)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise LlmAdapterError(
                f"HTTP {exc.code} from {self.provider} ({url}): {err_body[:400]}"
            ) from exc
        except urllib.error.URLError as exc:
            raise LlmAdapterError(f"Network error calling {self.provider}: {exc.reason}") from exc

    def _mock_reply(self, messages: list[dict[str, str]]) -> str:
        user_text = "\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
        if "FILE_CONTENT:" in user_text and "DIAGNOSTICS:" in user_text:
            # Deterministic mock C compiler repair
            m_code = re.search(r"```(?:c|h)?\n(.*?)```", user_text, re.DOTALL)
            code = m_code.group(1) if m_code else ""
            if "RCC_CR_HSEON_TYPO" in code:
                code = code.replace("RCC_CR_HSEON_TYPO", "RCC_CR_HSEON")
            if "PINBRIDGE_UNDEFINED_SYMBOL" in code:
                code = code.replace("PINBRIDGE_UNDEFINED_SYMBOL", "0")
            if "uint32_t" in code and "#include <stdint.h>" not in code:
                code = "#include <stdint.h>\n" + code
            return f"```c\n{code}```"

        return (
            "### PinBridge-EDA Automated Review Summary (mock)\n"
            "- Schematic check: verify UART TX/RX crossover, I2C pull-ups, and MCU AF conflicts.\n"
            "- PCB SI/PI check: prioritize unrouted nets, differential skew, return vias, and high-speed stubs.\n"
            "- Firmware linking: apply conservative clock prescalers for flagged high-speed buses."
        )


def extract_fenced_code(reply: str) -> str | None:
    """Extract the first fenced code block from an LLM reply."""
    m = re.search(r"```[A-Za-z0-9_+-]*\n(.*?)```", reply, re.DOTALL)
    if m:
        return m.group(1)
    return None


def make_compiler_heal_callback(
    client: LlmClient,
) -> Callable[[Path, int, str, str], str | None]:
    """Create a callback compatible with `CompilerSelfHealer.heal_and_build`."""

    def _callback(file_path: Path, line_num: int, error_msg: str, current_content: str) -> str | None:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an expert embedded C firmware engineer. Fix the compiler/static-analysis "
                    "error in the provided C/H file minimally without removing USER CODE blocks. "
                    "Return ONLY the complete corrected file inside a single ```c code block."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"FILE: {file_path.name} (line {line_num})\n"
                    f"DIAGNOSTICS: {error_msg}\n\n"
                    f"FILE_CONTENT:\n```c\n{current_content}\n```"
                ),
            },
        ]
        resp = client.chat(messages, temperature=0.0, max_tokens=4096)
        fixed = extract_fenced_code(resp.content)
        if fixed and fixed.strip() != current_content.strip():
            return fixed
        return None

    return _callback


def summarize_audit_with_llm(
    client: LlmClient,
    board_name: str,
    sch_summary: str,
    pcb_summary: str,
) -> LlmResponse:
    """Ask the configured LLM to synthesize prioritized HW/SW action recommendations."""
    messages = [
        {
            "role": "system",
            "content": (
                "You are PinBridge-EDA, an embedded hardware-software co-verification mentor. "
                "Provide a concise, prioritized action list linking schematic, PCB SI/PI, and firmware."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Board: {board_name}\n\n"
                f"Schematic Audit:\n{sch_summary}\n\n"
                f"PCB SI/PI Audit:\n{pcb_summary}\n"
            ),
        },
    ]
    return client.chat(messages, temperature=0.1, max_tokens=1024)
