"""Wrapper gọi LLM API dùng chung: retry, đếm token.

Các backend (tự động chọn theo env vars):
- Google AI Studio (GEMINI_API_KEY / GOOGLE_API_KEY): google-genai SDK, chi
  can API key, khong can GCP project.
- Gemini qua Google Cloud Vertex AI (--project / GOOGLE_CLOUD_PROJECT):
  google-genai SDK, xac thuc bang ADC cua gcloud.
- AICoworker proxy (LLM_PROVIDER=aicoworker): OpenAI SDK tới endpoint tương
  thích OpenAI, cấu hình hoàn toàn bằng environment.

Các backend dùng chung interface complete(system, messages, max_tokens).
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import httpx

NETWORK_ERRORS: tuple[type[BaseException], ...] = (
    httpx.HTTPError,
    ConnectionResetError,
    ConnectionRefusedError,
    ConnectionAbortedError,
    ConnectionError,
    TimeoutError,
    OSError,
)

try:
    import httpcore
    NETWORK_ERRORS = (
        httpx.HTTPError,
        httpcore.NetworkError,
        httpcore.ProtocolError,
        ConnectionResetError,
        ConnectionRefusedError,
        ConnectionAbortedError,
        ConnectionError,
        TimeoutError,
        OSError,
    )
except ImportError:
    pass


def _load_env_file(override: bool = True) -> None:
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[3] / ".env"):
        if candidate.is_file():
            try:
                for line in candidate.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k = line.split("=", 1)[0].strip()
                    # Provider proxy must be selected/configured by the
                    # process environment, never by a local config file.
                    if k == "LLM_PROVIDER" or k.startswith("AICOWORKER_LLM_"):
                        continue
                    _, v = line.split("=", 1)
                    v = v.strip().strip("'\"")
                    if k:
                        if override or k not in os.environ:
                            os.environ[k] = v
            except Exception:
                pass
            break

# --- Model mac dinh theo tung backend ---
ANTIGRAVITY_DEFAULT_MODEL = "gemini-4-neon-medium"
ANTIGRAVITY_FALLBACK_MODELS: list[str] = [
    "gemini-4-carbon-medium",
    "gemini-4-hydrogen-medium",
]
ANTIGRAVITY_PROVIDER_ALIASES = frozenset(
    {"antigravity", "agy", "antigravity-cli", "antigravity_cli", "google-antigravity"}
)
ANTIGRAVITY_MAX_RETRIES = 3
ANTIGRAVITY_DEFAULT_TIMEOUT = 900

VERTEX_DEFAULT_MODEL = "gemini-3.6-flash"
GOOGLE_AI_DEFAULT_MODEL = "gemini-3.7-flash"
GOOGLE_AI_FALLBACK_MODELS: list[str] = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.5-flash"]
AICOWORKER_LLM_DEFAULT_BASE_URL = "http://127.0.0.1:23334/v1"
AICOWORKER_PROVIDER_ALIASES = frozenset(
    {"aicoworker", "aicoworker-proxy", "aicoworker_proxy", "aicoworkerproxy"}
)


def _is_antigravity_provider(value: str | None) -> bool:
    normalized = (value or "").strip().lower().replace("_", "-")
    return normalized in ANTIGRAVITY_PROVIDER_ALIASES


def _is_aicoworker_provider(value: str | None) -> bool:
    normalized = (value or "").strip().lower().replace("_", "-")
    return normalized in AICOWORKER_PROVIDER_ALIASES


def _resolve_agy_binary() -> str | None:
    """Tìm binary Antigravity CLI (`agy`) trong PATH hoặc vị trí cài đặt chuẩn."""
    configured = (os.environ.get("ANTIGRAVITY_CLI_BIN") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        found = shutil.which(configured)
        if found:
            return found
        raise SystemExit(
            f"Không tìm thấy Antigravity CLI tại ANTIGRAVITY_CLI_BIN={configured!r}"
        )

    found = shutil.which("agy")
    if found:
        return found

    for candidate in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _normalize_antigravity_model(model: str | None) -> str:
    """Chuẩn hoá model cho Antigravity CLI, tự nâng cấp mã Gemini 2/3 cũ lên Gemini 4."""
    raw = (model or "").strip()
    if not raw or raw.startswith(("gemini-2.", "gemini-3.")):
        return ANTIGRAVITY_DEFAULT_MODEL
    return raw


# AICoworker is deliberately environment-only. Existing backends retain
# their historical .env loading behavior.
if not _is_aicoworker_provider(os.environ.get("LLM_PROVIDER")):
    _load_env_file()


# Aliases giu tuong thich nguoc (import tu ngoai)
DEFAULT_MODEL = ANTIGRAVITY_DEFAULT_MODEL
DEFAULT_REGION = "global"  # gemini-3.x-flash chi co o region "global"
MAX_RETRIES = 10

SETUP_HINT = (
    "Không tìm thấy API key hoặc GCP project. Chọn một trong các cách:\n"
    "\n"
    "  Cách 1 — Gemini API key (đơn giản nhất):\n"
    '    $env:GEMINI_API_KEY = "<api-key-từ aistudio.google.com>"\n'
    "\n"
    "  Cách 2 — Google Cloud Vertex AI:\n"
    '    $env:GOOGLE_CLOUD_PROJECT = "<gcp-project-id>"\n'
    "    gcloud auth application-default login\n"
)

GCP_PROJECT_HINT = SETUP_HINT


class LLMClient:
    def __init__(
        self,
        model: str | None = None,
        project_id: str | None = None,
        region: str | None = None,
    ):
        provider_env = (os.environ.get("LLM_PROVIDER") or "").strip()
        provider_norm = provider_env.lower().replace("_", "-")
        model_str = (model or os.environ.get("LLM_MODEL") or "").strip()

        if _is_aicoworker_provider(provider_env):
            self.provider = "aicoworker"
            self._init_aicoworker(model_str)
        elif provider_norm in ("openai", "deepseek") or model_str.startswith(
            ("deepseek", "gpt", "o1", "o3", "o4")
        ):
            self.provider = "openai"
            self._init_openai(model_str)
        elif _is_antigravity_provider(provider_env):
            self.provider = "antigravity"
            self._init_antigravity(model_str)
        elif provider_norm in ("gemini", "google", "google-ai", "vertex", "vertexai"):
            self.provider = "gemini"
            if provider_norm not in ("vertex", "vertexai") and (
                os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            ):
                self._init_google_ai(model)
            else:
                self._init_vertex(model, project_id, region)
        elif project_id is None and _resolve_agy_binary() is not None:
            self.provider = "antigravity"
            self._init_antigravity(model_str)
        else:
            self.provider = "gemini"
            if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
                # --- Backend 1: Google AI Studio (API key) ---
                self._init_google_ai(model)
            else:
                # --- Backend 2: Vertex AI (GCP) — backup ---
                self._init_vertex(model, project_id, region)

        self.input_tokens = 0
        self.output_tokens = 0
        # True neu lan goi gan nhat bi cat vi cham max_tokens
        self.last_truncated = False

    # ---- init helpers ----

    def _init_antigravity(self, model: str | None) -> None:
        """Khởi tạo backend Antigravity CLI (`agy` headless)."""
        agy_bin = _resolve_agy_binary()
        if not agy_bin:
            raise SystemExit(
                "Không tìm thấy Antigravity CLI (agy). "
                "Cài đặt `agy` hoặc đặt biến môi trường ANTIGRAVITY_CLI_BIN."
            )
        self._agy_bin = agy_bin
        self.model = _normalize_antigravity_model(model)
        fallback_raw = os.environ.get("ANTIGRAVITY_FALLBACK_MODELS")
        if fallback_raw is not None:
            fallbacks = _parse_fallback_models(fallback_raw, self.model)
        else:
            fallbacks = [m for m in ANTIGRAVITY_FALLBACK_MODELS if m != self.model]
        self._antigravity_fallback_models = tuple(fallbacks)
        self._fallback_models = tuple(fallbacks)
        try:
            self._agy_timeout = max(30, int(os.environ.get("ANTIGRAVITY_CLI_TIMEOUT") or ANTIGRAVITY_DEFAULT_TIMEOUT))
        except ValueError:
            self._agy_timeout = ANTIGRAVITY_DEFAULT_TIMEOUT
        print(
            f"  Backend: Antigravity CLI — model {self.model} "
            f"(fallback {len(self._antigravity_fallback_models)})",
            file=sys.stderr,
        )


    def _init_google_ai(self, model: str | None) -> None:
        from google import genai

        _load_env_file(override=True)
        keys_str = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not keys_str:
            raise SystemExit("Không tìm thấy GEMINI_API_KEY")
            
        self._api_keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        self._current_key_idx = 0
        
        try:
            self.client = genai.Client(api_key=self._api_keys[self._current_key_idx])
        except Exception as exc:
            raise SystemExit(
                f"Không khởi tạo được Google AI client: {exc}\n"
                "Kiểm tra API key có đúng không (lấy tại aistudio.google.com)"
            )
        self.model = model or GOOGLE_AI_DEFAULT_MODEL
        self._fallback_models = [m for m in GOOGLE_AI_FALLBACK_MODELS if m != self.model]
        print(f"  Backend: Google AI Studio — model {self.model} (sẵn sàng {len(self._api_keys)} API keys)", file=sys.stderr)

    def _init_vertex(self, model: str | None, project_id: str | None, region: str | None) -> None:
        self.client = _make_vertex_client(project_id, region)
        self.model = model or VERTEX_DEFAULT_MODEL
        self._fallback_models = []
        print(f"  Backend: Vertex AI — model {self.model}", file=sys.stderr)

    def _init_openai(self, model: str) -> None:
        import openai
        _load_env_file(override=True)
        
        self.model = model
        
        if model.startswith("deepseek"):
            api_key = os.environ.get("DEEPSEEK_API_KEY")
            if not api_key:
                raise SystemExit("Không tìm thấy DEEPSEEK_API_KEY")
            self.client = openai.OpenAI(api_key=api_key, base_url="https://api.deepseek.com/v1")
            print(f"  Backend: DeepSeek API — model {self.model}", file=sys.stderr)
        else:
            api_key = os.environ.get("OPENAI_API_KEY")
            if not api_key:
                raise SystemExit("Không tìm thấy OPENAI_API_KEY")
            self.client = openai.OpenAI(api_key=api_key)
            print(f"  Backend: OpenAI API — model {self.model}", file=sys.stderr)
            
        self._fallback_models = []

    def _init_aicoworker(self, _model: str | None) -> None:
        """Khởi tạo OpenAI-compatible AICoworker proxy từ environment."""
        import openai

        api_key = (os.environ.get("AICOWORKER_LLM_API_KEY") or "").strip()
        if not api_key:
            raise SystemExit(
                "Không tìm thấy AICOWORKER_LLM_API_KEY "
                "(bắt buộc khi LLM_PROVIDER=aicoworker)"
            )

        # Proxy configuration is environment-only; unlike the legacy backends,
        # CLI/model constructor overrides are intentionally ignored here.
        selected_model = (os.environ.get("LLM_MODEL") or "").strip()
        if not selected_model:
            raise SystemExit(
                "Không tìm thấy LLM_MODEL (bắt buộc khi LLM_PROVIDER=aicoworker)"
            )

        base_url = (
            os.environ.get("AICOWORKER_LLM_BASE_URL")
            or AICOWORKER_LLM_DEFAULT_BASE_URL
        ).strip() or AICOWORKER_LLM_DEFAULT_BASE_URL
        fallback_models = _parse_fallback_models(
            os.environ.get("AICOWORKER_LLM_FALLBACK_MODELS"), selected_model
        )

        try:
            self.client = openai.OpenAI(api_key=api_key, base_url=base_url)
        except Exception as exc:
            # Không đưa exception/URL vào stderr: SDK có thể phản chiếu thông tin
            # nhạy cảm từ cấu hình endpoint.
            raise SystemExit(
                "Không khởi tạo được AICoworker LLM proxy; "
                "kiểm tra AICOWORKER_LLM_BASE_URL và API key"
            ) from exc

        self.model = selected_model
        # Tuple immutable: mỗi complete() sẽ tạo thứ tự fallback cục bộ mới.
        self._aicoworker_fallback_models = tuple(fallback_models)
        self._fallback_models = tuple(fallback_models)
        print(
            f"  Backend: AICoworker proxy — model {self.model} "
            f"(fallback {len(fallback_models)})",
            file=sys.stderr,
        )

    # ---- API calls ----

    def complete(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int = 8000,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> str:
        """Goi API voi retry/backoff; tra ve text cua response.

        json_mode=True: yeu cau model tra JSON hop le.
        temperature=None: dung mac dinh cua provider.

        Neu output bi cat vi cham max_tokens, goi lai MOT lan voi gap doi han
        muc. Van bi cat: JSON thi raise LLMTruncatedError (JSON cut cut la vo
        dung), van ban thuong thi canh bao va tra ve phan da co.
        """
        text = self._dispatch(system, messages, max_tokens, json_mode, temperature)
        if not self.last_truncated:
            return text

        retry_tokens = min(max_tokens * 2, MAX_OUTPUT_TOKENS_CAP)
        if retry_tokens > max_tokens:
            print(
                f"  [truncated] Output cham max_tokens={max_tokens}, thu lai voi {retry_tokens}...",
                file=sys.stderr,
            )
            text = self._dispatch(system, messages, retry_tokens, json_mode, temperature)
            if not self.last_truncated:
                return text

        if json_mode:
            raise LLMTruncatedError(
                f"Output JSON bi cat o max_tokens={retry_tokens} ({len(text)} ky tu)"
            )
        print(f"  ⚠️ [truncated] Output van bi cat o max_tokens={retry_tokens}.", file=sys.stderr)
        return text

    def _dispatch(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool,
        temperature: float | None,
    ) -> str:
        self.last_truncated = False
        if self.provider == "antigravity":
            return self._complete_antigravity(system, messages, max_tokens, json_mode, temperature)
        if self.provider == "aicoworker":
            return self._complete_aicoworker(system, messages, max_tokens, json_mode, temperature)
        if self.provider == "openai":
            return self._complete_openai(system, messages, max_tokens, json_mode, temperature)
        return self._complete_gemini(system, messages, max_tokens, json_mode, temperature)

    def _complete_antigravity(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> str:
        """Gọi Antigravity CLI (`agy`) ở chế độ headless, retry & fallback model Gemini 4."""
        models = [self.model, *self._antigravity_fallback_models]
        with tempfile.TemporaryDirectory(prefix="hearo_agy_") as tmpdir:
            prompt_text, has_images = _build_antigravity_prompt(
                system=system,
                messages=messages,
                json_mode=json_mode,
                workdir=Path(tmpdir),
            )
            settings_json = json.dumps(
                {
                    "agentMode": "",
                    "modelProvider": "",
                    "toolPermission": "request-review" if has_images else "strict",
                    "historySize": 0,
                    "notifications": False,
                    "showTips": False,
                    "showFeedbackSurvey": False,
                }
            )
            last_exc: Exception | None = None
            for model_index, model in enumerate(models):
                try:
                    return self._complete_antigravity_model(
                        model=model,
                        prompt_text=prompt_text,
                        settings_json=settings_json,
                        cwd=tmpdir,
                        json_mode=json_mode,
                    )
                except _AntigravityAuthError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if model_index >= len(models) - 1:
                        raise
                    next_model = models[model_index + 1]
                    print(
                        f"  [antigravity fallback] Model {model} tạm thời không khả dụng; "
                        f"chuyển sang {next_model}",
                        file=sys.stderr,
                    )
            if last_exc:
                raise last_exc
        raise RuntimeError("Antigravity CLI không còn model dự phòng")

    def _complete_antigravity_model(
        self,
        *,
        model: str,
        prompt_text: str,
        settings_json: str,
        cwd: str,
        json_mode: bool,
    ) -> str:
        cmd = [
            self._agy_bin,
            "--input-format",
            "text",
            "--output-format",
            "json",
            "--model",
            model,
            "--disable-slash-commands",
            "--settings",
            settings_json,
        ]
        delay = 5.0
        for attempt in range(1, ANTIGRAVITY_MAX_RETRIES + 1):
            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt_text,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    timeout=self._agy_timeout,
                )
            except subprocess.TimeoutExpired as exc:
                if attempt == ANTIGRAVITY_MAX_RETRIES:
                    raise RuntimeError(
                        f"Antigravity CLI ({model}) timeout sau {self._agy_timeout}s"
                    ) from exc
                print(
                    f"  [antigravity retry {attempt}/{ANTIGRAVITY_MAX_RETRIES}] "
                    f"Timeout; chờ {delay:.0f}s...",
                    file=sys.stderr,
                )
                time.sleep(delay)
                delay = min(delay * 2, 30.0)
                continue

            payload = _parse_antigravity_json_output(proc.stdout)
            status = str((payload or {}).get("status") or "").upper()
            if proc.returncode == 0 and payload and status == "SUCCESS":
                usage = payload.get("usage") or {}
                self.input_tokens += int(usage.get("input_tokens") or 0)
                self.output_tokens += int(usage.get("output_tokens") or 0)
                text = str(payload.get("response") or "")
                return _strip_json_fence(text) if json_mode else text

            err_msg = (
                str((payload or {}).get("error") or "").strip()
                or proc.stderr.strip()
                or proc.stdout.strip()
                or f"agy exited with code {proc.returncode}"
            )
            err_lower = err_msg.lower()
            if any(
                tok in err_lower
                for tok in ("authentication required", "not logged in", "unauthenticated", "login required")
            ):
                raise _AntigravityAuthError(
                    f"Antigravity CLI chưa đăng nhập hoặc hết phiên: {err_msg}"
                )
            if any(
                tok in err_lower
                for tok in ("not recognized as a known model", "invalid model selection")
            ):
                raise RuntimeError(f"Antigravity model không hợp lệ ({model}): {err_msg}")

            if attempt == ANTIGRAVITY_MAX_RETRIES:
                raise RuntimeError(f"Antigravity CLI lỗi ({model}): {err_msg}")

            print(
                f"  [antigravity retry {attempt}/{ANTIGRAVITY_MAX_RETRIES}] "
                f"{err_msg[:160]}; chờ {delay:.0f}s...",
                file=sys.stderr,
            )
            time.sleep(delay)
            delay = min(delay * 2, 30.0)

        raise RuntimeError("Đã vượt quá số lần thử lại của Antigravity CLI")

    def _complete_openai(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> str:
        import openai

        oai_messages = _to_openai_messages(system, messages)
                
        kwargs = {
            "model": self.model,
            "messages": oai_messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None and not _rejects_temperature(self.model):
            kwargs["temperature"] = temperature
        
        if json_mode:
            # DeepSeek hỗ trợ response_format={"type": "json_object"}
            kwargs["response_format"] = {"type": "json_object"}
            
        delay = 5.0
        last_exc: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = self.client.chat.completions.create(**kwargs)
                self._record_openai_usage(resp)
                self.last_truncated = _openai_truncated(resp)
                choices = getattr(resp, "choices", None) or []
                if not choices:
                    raise RuntimeError("Phản hồi OpenAI không có choices")
                return choices[0].message.content or ""
            except (openai.RateLimitError, openai.APIError) as exc:
                last_exc = exc
                if attempt == MAX_RETRIES:
                    raise
                _print_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except NETWORK_ERRORS as exc:
                last_exc = exc
                if attempt == MAX_RETRIES:
                    raise
                _print_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except Exception as exc:
                last_exc = exc
                msg_lower = str(exc).lower()
                if any(w in msg_lower for w in ("connection reset", "broken pipe", "peer closed", "network", "timeout", "errno 54")):
                    if attempt == MAX_RETRIES:
                        raise
                    _print_retry(attempt, exc, delay)
                    time.sleep(delay)
                    delay = min(delay * 2, 60)
                    continue
                raise
        if last_exc:
            raise last_exc
        raise RuntimeError("Đã vượt quá số lần thử lại tối đa")

    def _complete_aicoworker(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> str:
        """Gọi proxy, retry lỗi tạm thời rồi xoay fallback model theo thứ tự."""
        import openai

        oai_messages = _to_openai_messages(system, messages)
        # Không pop/mutate self._aicoworker_fallback_models: mỗi lần gọi bắt đầu
        # lại với primary và một thứ tự fallback mới.
        models = [self.model, *self._aicoworker_fallback_models]
        kwargs = {
            "messages": oai_messages,
            "max_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if temperature is not None:
            kwargs["temperature"] = temperature

        for model_index, model in enumerate(models):
            try:
                return self._complete_aicoworker_model(
                    openai, model, kwargs
                )
            except Exception as exc:
                if not _is_retryable_aicoworker_error(exc, openai):
                    raise
                if model_index >= len(models) - 1:
                    raise
                next_model = models[model_index + 1]
                print(
                    f"  [aicoworker fallback] Model {model} tạm thời không khả dụng; "
                    f"chuyển sang {next_model}",
                    file=sys.stderr,
                )

        raise RuntimeError("AICoworker không còn model dự phòng")

    def _complete_aicoworker_model(self, openai, model: str, kwargs: dict) -> str:
        delay = 5.0
        request_kwargs = {"model": model, **kwargs}

        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = self.client.chat.completions.create(**request_kwargs)
                self._record_openai_usage(resp)
                self.last_truncated = _openai_truncated(resp)
                choices = getattr(resp, "choices", None) or []
                if not choices:
                    raise RuntimeError("Phản hồi AICoworker không có choices")
                return choices[0].message.content or ""
            except openai.APIError as exc:
                if not _is_retryable_aicoworker_error(exc, openai):
                    raise
                if attempt == MAX_RETRIES:
                    raise
                _print_aicoworker_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except NETWORK_ERRORS as exc:
                if not _is_retryable_aicoworker_error(exc, openai):
                    raise
                if attempt == MAX_RETRIES:
                    raise
                _print_aicoworker_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except Exception as exc:
                if not _is_retryable_aicoworker_error(exc, openai):
                    raise
                if attempt == MAX_RETRIES:
                    raise
                _print_aicoworker_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)

        raise RuntimeError("Đã vượt quá số lần thử lại tối đa của AICoworker")

    def _record_openai_usage(self, resp) -> None:
        usage = getattr(resp, "usage", None)
        if usage is not None:
            self.input_tokens += getattr(usage, "prompt_tokens", 0) or 0
            self.output_tokens += getattr(usage, "completion_tokens", 0) or 0

    def _complete_gemini(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> str:
        from google.genai import errors, types
        import google.genai as genai

        contents = _to_gemini_contents(messages)
        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=max_tokens,
            response_mime_type="application/json" if json_mode else None,
            temperature=temperature,
        )
        delay = 5.0
        keys_tried = 0
        model_consecutive_failures = 0
        last_exc: Exception | None = None
        attempt = 0
        max_attempts = MAX_RETRIES

        while attempt < max_attempts:
            attempt += 1
            try:
                resp = self.client.models.generate_content(
                    model=self.model, contents=contents, config=config
                )
                usage = resp.usage_metadata
                if usage is not None:
                    self.input_tokens += usage.prompt_token_count or 0
                    self.output_tokens += (usage.candidates_token_count or 0) + (
                        usage.thoughts_token_count or 0
                    )
                model_consecutive_failures = 0
                self.last_truncated = _gemini_truncated(resp)
                return resp.text or ""
            except errors.APIError as exc:
                last_exc = exc
                model_consecutive_failures += 1
                code = getattr(exc, "code", None) or 0
                msg = str(exc)
                is_daily_quota = code == 429 and any(x in msg.lower() for x in ("perday", "freetierperday", "daily", "requestsperday", "perdayperprojectpermodel"))
                is_rate_limit = code == 429 and not is_daily_quota
                is_unavailable = code in (500, 502, 503, 504) or "UNAVAILABLE" in msg or "high demand" in msg.lower()

                # 1. Neu la 429 hoac 503/server busy va con API key chua thu: xoay sang key tiep theo
                if (is_daily_quota or is_rate_limit or is_unavailable) and hasattr(self, "_api_keys") and len(self._api_keys) > 1 and keys_tried < len(self._api_keys) - 1:
                    keys_tried += 1
                    self._current_key_idx = (self._current_key_idx + 1) % len(self._api_keys)
                    print(f"  [fallback] API key chạm giới hạn / tải cao, chuyển sang key dự phòng (index: {self._current_key_idx})...", file=sys.stderr)
                    self.client = genai.Client(api_key=self._api_keys[self._current_key_idx])
                    continue

                # 2. Fallback sang model tiep theo khi tat ca key da duoc thu tren model hien tai
                if (is_daily_quota or keys_tried >= len(self._api_keys) - 1) and hasattr(self, "_fallback_models") and self._fallback_models:
                    old_model = self.model
                    self.model = self._fallback_models.pop(0)
                    reason = "hết quota ngày" if is_daily_quota else "tất cả API keys chạm giới hạn / tải cao"
                    print(
                        f"  [fallback] Model {old_model} {reason} ({code}), chuyển sang {self.model}...",
                        file=sys.stderr,
                    )
                    keys_tried = 0
                    model_consecutive_failures = 0
                    attempt = 0
                    continue

                # 3. Neu khong con model fallback va la rate limit phut (RPM/TPM) hoac 503 tam thoi: reset keys_tried va nghi cho qua dot gioi han
                if is_rate_limit or is_unavailable:
                    keys_tried = 0
                    sleep_time = max(delay, 25)
                    m_wait = re.search(r"retry in (\d+(?:\.\d+)?)s", msg, re.IGNORECASE)
                    if m_wait:
                        sleep_time = max(sleep_time, int(float(m_wait.group(1))) + 3)
                    print(f"  [rate-limit] Đã xoay hết các API key, tạm nghỉ {sleep_time}s chờ reset giới hạn phút...", file=sys.stderr)
                    time.sleep(sleep_time)
                    delay = min(delay * 2, 60)
                    continue

                if code not in (429,) and code < 500:
                    raise  # 4xx khac (sai project, bad request) thi khong retry
                if attempt >= max_attempts:
                    raise
                _print_retry(attempt, exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except NETWORK_ERRORS as exc:
                last_exc = exc
                if attempt >= max_attempts:
                    raise
                _print_retry(attempt, exc, delay)
                # Lam moi client de reset connection pool cua httpx
                if hasattr(self, "_api_keys") and self._api_keys:
                    try:
                        self.client = genai.Client(api_key=self._api_keys[self._current_key_idx])
                    except Exception:
                        pass
                time.sleep(delay)
                delay = min(delay * 2, 60)
            except Exception as exc:
                last_exc = exc
                msg_lower = str(exc).lower()
                if any(w in msg_lower for w in ("connection reset", "broken pipe", "peer closed", "network", "timeout", "errno 54")):
                    if attempt >= max_attempts:
                        raise
                    _print_retry(attempt, exc, delay)
                    if hasattr(self, "_api_keys") and self._api_keys:
                        try:
                            self.client = genai.Client(api_key=self._api_keys[self._current_key_idx])
                        except Exception:
                            pass
                    time.sleep(delay)
                    delay = min(delay * 2, 60)
                    continue
                raise
        if last_exc:
            raise last_exc
        raise RuntimeError("Đã vượt quá số lần thử lại tối đa")



    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMTruncatedError(RuntimeError):
    """Output bi cat vi cham max_tokens ngay ca sau khi tang han muc."""


class _AntigravityAuthError(RuntimeError):
    """Lỗi xác thực Antigravity CLI không thể retry/fallback."""


_IMAGE_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _build_antigravity_prompt(
    *,
    system: str,
    messages: list[dict],
    json_mode: bool,
    workdir: Path,
) -> tuple[str, bool]:
    """Đóng gói system + messages (kèm ảnh đính kèm nếu có) thành prompt cho `agy`."""
    has_images = False
    img_counter = 0
    rendered_turns: list[tuple[str, str]] = []

    for msg in messages:
        role = "User" if msg.get("role") == "user" else "Assistant"
        content = msg.get("content", "")
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                btype = block.get("type")
                if btype == "text":
                    parts.append(str(block.get("text") or ""))
                elif btype == "image":
                    src = block.get("source") or {}
                    media_type = str(src.get("media_type") or "image/png").lower()
                    ext = _IMAGE_EXT_BY_MIME.get(media_type, ".png")
                    img_counter += 1
                    img_name = f"attachment_{img_counter}{ext}"
                    (workdir / img_name).write_bytes(
                        base64.standard_b64decode(src["data"])
                    )
                    has_images = True
                    parts.append(
                        f"[Attached image file in current directory: {img_name} — inspect it with view_file]"
                    )
            text_body = "\n".join(p for p in parts if p)
        else:
            text_body = str(content or "")
        rendered_turns.append((role, text_body))

    header_lines = [
        (
            "Use ONLY view_file to inspect the attached image file(s) in the current directory; "
            "do NOT call any other tools, slash commands, or subagents, and reply directly."
            if has_images
            else "Do NOT call any tools, slash commands, or subagents. Reply directly using only the provided text."
        )
    ]
    if json_mode:
        header_lines.append(
            "IMPORTANT: Output ONLY valid raw JSON without markdown code fences (no ```json or ```) and without extra commentary."
        )

    sections = ["\n".join(header_lines)]
    if (system or "").strip():
        sections.append(f"<system_instructions>\n{system.strip()}\n</system_instructions>")

    if len(rendered_turns) == 1 and rendered_turns[0][0] == "User":
        sections.append(rendered_turns[0][1])
    else:
        conv_lines = [f"[{role}]\n{body}" for role, body in rendered_turns]
        sections.append("\n\n".join(conv_lines))

    return "\n\n".join(sections), has_images


def _parse_antigravity_json_output(stdout: str) -> dict | None:
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    return None


def _strip_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    match = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", cleaned, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


# Tran tren khi tu dong tang max_tokens cho lan goi lai.
MAX_OUTPUT_TOKENS_CAP = 65536


def _rejects_temperature(model: str) -> bool:
    """Model suy luan cua OpenAI (o1/o3...) bao loi neu gui temperature."""
    return model.startswith(("o1", "o3", "o4"))


def _openai_truncated(resp) -> bool:
    choices = getattr(resp, "choices", None) or []
    return bool(choices) and getattr(choices[0], "finish_reason", None) == "length"


def _gemini_truncated(resp) -> bool:
    candidates = getattr(resp, "candidates", None) or []
    if not candidates:
        return False
    reason = getattr(candidates[0], "finish_reason", None)
    name = getattr(reason, "name", None) or str(reason or "")
    return name.upper().endswith("MAX_TOKENS")


def _parse_fallback_models(raw: str | None, primary: str) -> list[str]:
    """Đọc fallback theo thứ tự, loại mục rỗng/trùng primary/trùng nhau."""
    models: list[str] = []
    for candidate in (raw or "").split(","):
        model = candidate.strip()
        if model and model != primary and model not in models:
            models.append(model)
    return models


def _to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    """Chuyển message text/image hiện có sang format OpenAI chat completions."""
    oai_messages = [{"role": "system", "content": system}]
    for msg in messages:
        role = "user" if msg.get("role") == "user" else "assistant"
        content = msg.get("content", "")
        if isinstance(content, list):
            oai_content = []
            for block in content:
                if block.get("type") == "text":
                    oai_content.append({"type": "text", "text": block["text"]})
                elif block.get("type") == "image":
                    src = block["source"]
                    oai_content.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"},
                    })
            oai_messages.append({"role": role, "content": oai_content})
        else:
            oai_messages.append({"role": role, "content": content})
    return oai_messages


def _openai_status_code(exc: Exception) -> int | None:
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
    return status_code if isinstance(status_code, int) else None


def _looks_like_network_failure(exc: Exception) -> bool:
    if isinstance(exc, NETWORK_ERRORS):
        return True
    name = type(exc).__name__.lower()
    if any(token in name for token in ("connection", "timeout", "network")):
        return True
    message = str(exc).lower()
    return any(
        token in message
        for token in ("connection reset", "broken pipe", "peer closed", "network", "timeout", "errno 54")
    )


def _is_retryable_aicoworker_error(exc: Exception, openai) -> bool:
    """Chỉ retry 429, 5xx, lỗi SDK không có status và lỗi mạng."""
    status_code = _openai_status_code(exc)
    if status_code is not None:
        return status_code == 429 or status_code >= 500

    api_error_type = getattr(openai, "APIError", None)
    if api_error_type is not None and isinstance(exc, api_error_type):
        return True

    return _looks_like_network_failure(exc)


def _print_aicoworker_retry(attempt: int, exc: Exception, delay: float) -> None:
    # Chỉ in loại lỗi; message của SDK có thể chứa URL/header nhạy cảm.
    print(
        f"  [aicoworker retry {attempt}/{MAX_RETRIES}] "
        f"{type(exc).__name__}; chờ {delay:.0f}s...",
        file=sys.stderr,
    )


def _print_retry(attempt: int, exc: Exception, delay: float) -> None:
    print(
        f"  [retry {attempt}/{MAX_RETRIES}] {type(exc).__name__}: {exc} — "
        f"chờ {delay:.0f}s...",
        file=sys.stderr,
    )


def _to_gemini_contents(messages: list[dict]):
    """Chuyen message (text + image base64) sang dinh dang google-genai."""
    from google.genai import types

    contents = []
    for msg in messages:
        parts = []
        content = msg.get("content", "")
        if isinstance(content, str):
            parts.append(types.Part.from_text(text=content))
        else:
            for block in content:
                if block.get("type") == "text":
                    parts.append(types.Part.from_text(text=block["text"]))
                elif block.get("type") == "image":
                    src = block["source"]
                    parts.append(
                        types.Part.from_bytes(
                            data=base64.standard_b64decode(src["data"]),
                            mime_type=src["media_type"],
                        )
                    )
        role = "user" if msg.get("role") == "user" else "model"
        contents.append(types.Content(role=role, parts=parts))
    return contents


def _prefer_gcloud_login() -> None:
    """Uu tien tai khoan gcloud (ADC) hon service account tu bien moi truong.

    GOOGLE_APPLICATION_CREDENTIALS dung dau thu tu uu tien cua Google, nen mot
    service account do cong cu khac dat se lam vo hieu `gcloud auth
    application-default login`. Neu may da co ADC cua gcloud thi dung no.
    """
    sa_env = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not sa_env:
        return
    try:
        from google.auth import _cloud_sdk

        adc_path = _cloud_sdk.get_application_default_credentials_path()
    except Exception:
        return  # khong xac dinh duoc -> giu hanh vi mac dinh cua Google
    if not os.path.exists(adc_path):
        return  # khong co gcloud login -> service account la lua chon duy nhat
    os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    print(
        f"  (bỏ qua service account {sa_env} — dùng tài khoản gcloud đã đăng nhập)",
        file=sys.stderr,
    )


def _make_vertex_client(project_id: str | None, region: str | None):
    from google import genai

    _prefer_gcloud_login()
    project = (
        project_id
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
    )
    if not project:
        raise SystemExit(SETUP_HINT)
    reg = (
        region
        or os.environ.get("GOOGLE_CLOUD_LOCATION")
        or os.environ.get("CLOUD_ML_REGION")
        or DEFAULT_REGION
    )
    try:
        return genai.Client(vertexai=True, project=project, location=reg)
    except Exception as exc:  # thieu ADC -> google.auth.DefaultCredentialsError
        raise SystemExit(
            f"Không khởi tạo được Gemini client: {exc}\n"
            "Kiểm tra đã đăng nhập Google Cloud chưa:\n"
            "  gcloud auth application-default login"
        )
