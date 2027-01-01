"""Run a MAF role against the Azure OpenAI Responses API."""
import asyncio
import io
import os
import re
from contextlib import AsyncExitStack
from urllib.parse import urlsplit
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field

from .config import MODE, credential, required

ROLES = ("A1", "A2", "A3")
PRIMARY_MODEL = "gpt-5-mini"
RUNTIME = "Azure OpenAI Responses API (MAF)"
SCOPE = "https://cognitiveservices.azure.com/.default"


class DirectModelError(RuntimeError):
    """An inference failure with diagnostics safe to persist."""


class StructuredOutputError(DirectModelError):
    """The model returned invalid structured output."""


class ModelInvocationTimeout(DirectModelError):
    """An individual model invocation exceeded its wall-clock budget."""


class InvocationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    model: str = Field(min_length=1)
    data: dict
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    source_reads: list[str] = Field(default_factory=list)
    tool_calls: list[dict] = Field(default_factory=list)
    structured_attempts: int = Field(default=1, ge=1)


def direct_settings():
    endpoint, = required("AZURE_OPENAI_ENDPOINT")
    primary = os.getenv("AZURE_OPENAI_DEPLOYMENT") or PRIMARY_MODEL
    if primary != PRIMARY_MODEL:
        raise ValueError("The approved deployment for A1?A3 is gpt-5-mini.")
    url = urlsplit(endpoint.rstrip("/"))
    if (url.scheme != "https" or not url.hostname or
            not url.hostname.endswith((".openai.azure.com", ".services.ai.azure.com")) or
            url.netloc != url.hostname or url.query or url.fragment or
            url.path not in {"", "/openai/v1", "/openai/v1/responses"}):
        raise ValueError("AZURE_OPENAI_ENDPOINT must be an HTTPS Azure model resource or Responses API URL.")
    return {"endpoint": f"https://{url.hostname}/openai/v1/", "primary": primary}


def local_api_key(mode=MODE):
    """Read local inference credentials, preserving the legacy API_KEY setting."""
    if mode != "local":
        return ""
    return (os.getenv("AZURE_OPENAI_API_KEY") or os.getenv("API_KEY") or "").strip()


class DirectAgent:
    def __init__(self, role, settings=None, *, request_hooks=None, max_retries=2, max_output_tokens=None,
                 response_check=None, retry_marker=None):
        if role not in ROLES:
            raise ValueError("Agent role is outside the approved registry.")
        settings = settings if settings is not None else direct_settings()
        self.role = role
        self.endpoint = settings["endpoint"]
        self.model = PRIMARY_MODEL
        self.request_hooks = request_hooks
        self.max_retries = max_retries
        self.max_output_tokens = max_output_tokens
        self.response_check = response_check
        self.retry_marker = retry_marker
        self.resources = AsyncExitStack()

    async def __aenter__(self):
        from agent_framework.openai import OpenAIChatClient
        from azure.identity import get_bearer_token_provider
        from openai import AsyncOpenAI, DefaultAsyncHttpxClient

        async with AsyncExitStack() as resources:
            key = local_api_key()
            if key:
                auth = key
            else:
                identity = credential()
                resources.callback(identity.close)
                get_token = get_bearer_token_provider(identity, SCOPE)
                token_lock = asyncio.Lock()

                async def get_access_token():
                    # A cold provider cache can otherwise start an Azure CLI process per concurrent request.
                    async with token_lock:
                        return await asyncio.to_thread(get_token)

                auth = get_access_token
            transport = {}
            if self.request_hooks is not None:
                transport["http_client"] = await resources.enter_async_context(
                    DefaultAsyncHttpxClient(event_hooks=self.request_hooks))
            client = await resources.enter_async_context(AsyncOpenAI(
                base_url=self.endpoint, api_key=auth, max_retries=self.max_retries, timeout=120, **transport))
            self.client = OpenAIChatClient(model=self.model, async_client=client)
            self.resources = resources.pop_all()
        return self

    async def __aexit__(self, *args):
        await self.resources.__aexit__(*args)

    async def invoke(self, payload, *, feedback_routing=False, sources=None):
        from agent_framework.exceptions import ChatClientException
        from openai import APIConnectionError, APIStatusError

        from .agent_runner import InvalidModelOutput, OutputValidationFailed, run_role

        try:
            result = await run_role(self.role, payload, self.client, self.model,
                                    feedback_routing=feedback_routing, sources=sources,
                                    max_output_tokens=self.max_output_tokens,
                                    response_check=self.response_check, retry_marker=self.retry_marker)
        except TimeoutError as exc:
            raise ModelInvocationTimeout(f"{self.role} on deployment {self.model} exceeded the invocation timeout.") from exc
        except OutputValidationFailed as exc:
            raise StructuredOutputError(f"{self.role} on deployment {self.model}: {exc}") from exc
        except InvalidModelOutput as exc:
            raise DirectModelError(f"{self.role} on deployment {self.model}: {exc}") from exc
        except (ChatClientException, APIStatusError, APIConnectionError) as exc:
            provider_error = exc.__cause__ if isinstance(exc, ChatClientException) else exc
            if isinstance(provider_error, APIStatusError):
                detail = f"HTTP {provider_error.status_code}"
                if isinstance(provider_error.code, str) and re.fullmatch(
                        r"[A-Za-z][A-Za-z0-9_.-]{0,79}", provider_error.code):
                    detail += f"; Azure code {provider_error.code}"
                request_id = (provider_error.response.headers.get("apim-request-id")
                              or provider_error.request_id or "")
                if re.fullmatch(r"[A-Za-z0-9_-]{12,80}", request_id):
                    detail += f"; request ID {request_id}"
                if provider_error.status_code == 400 and provider_error.code == "context_length_exceeded":
                    raise StructuredOutputError(f"{self.role} on deployment {self.model} exceeded Azure's request context ({detail}).") from exc
            else:
                detail = type(provider_error or exc).__name__
            raise DirectModelError(f"{self.role} could not invoke deployment {self.model} ({detail}).") from exc
        if not result.input_tokens or not result.output_tokens:
            raise DirectModelError(f"{self.role} returned no model usage for deployment {self.model}.")
        return result


async def check_model():
    """Verify each approved agent and its deployment using a built-in input."""
    from .agents import AgentContext
    from .discovery import discover
    from .source_evidence import SourceEvidence

    settings = direct_settings()
    path = "DEMO/DOCUMENTATION_CHECK.RPGLE"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(path, "**free\nif status = 'OPEN';\n  eligible = *on;\nendif;\n")
    archive = buffer.getvalue()
    sources = SourceEvidence(archive, discover(archive))
    evidence, = sources.spans(path)
    claim = {"id": "C1", "section": "rules", "text": "The OPEN branch sets eligibility on.",
             "evidence": [evidence["id"]], "certainty": "observed"}
    checks = []
    for role in ROLES:
        section = "database" if role == "A2" else "rules"
        refs = [{key: value for key, value in evidence.items() if key != "source"}] if role == "A3" else [evidence]
        payload = AgentContext(evidence=refs, claims=[claim] if role == "A3" else [],
                               feedback="", sections=[section], scope=path)
        try:
            async with DirectAgent(role, settings) as agent:
                result = await agent.invoke(payload.model_dump(mode="json"), sources=sources)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DirectModelError) else type(exc).__name__
            raise RuntimeError(f"{role} on Azure OpenAI failed the live model check ({detail}). "
                               "Check resource access, deployment name, and your API key or Entra sign-in.") from exc
        checks.append({"role": role, "model": result.model, "input_tokens": result.input_tokens,
                       "output_tokens": result.output_tokens})
    return {"runtime": RUNTIME, "roles": checks}
