from typing import Literal

from pydantic import Field, field_validator

from omnicore.schemas import WireModel


class TextError(Exception):
    def __init__(self, code: str, status: int = 400, detail: str | None = None):
        self.code = code
        self.status = status
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class GenerationParameters(WireModel):
    temperature: float = Field(default=0.7, ge=0, le=2)
    top_p: float = Field(default=0.9, gt=0, le=1)
    top_k: int = Field(default=40, ge=0, le=1000)
    min_p: float | None = Field(default=None, ge=0, le=1)
    repeat_penalty: float = Field(default=1.1, gt=0, le=3)
    max_tokens: int | None = Field(default=256, ge=-1, le=1_048_576)
    context_size: int = Field(default=2048, ge=128, le=1_048_576)
    seed: int = Field(default=0, ge=0, le=2**31 - 1)
    system_prompt: str = Field(default="", max_length=16384)
    gpu_layers: int = Field(default=0, ge=0, le=999)
    gpu_offload_mode: Literal["auto", "max", "manual", "cpu"] | None = None
    threads: int | None = Field(default=None, ge=1, le=256)
    threads_batch: int | None = Field(default=None, ge=1, le=256)
    thinking: bool = False
    enable_thinking: bool | None = None
    flash_attention: bool | None = None
    device: str = Field(default="cpu", pattern=r"^(cpu|auto|[A-Za-z0-9][A-Za-z0-9_.:-]{0,63})$")
    cache_type_k: Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl"] = "f16"
    cache_type_v: Literal["f16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1", "iq4_nl"] = "f16"
    kv_offload: bool | None = None
    batch_size: int | None = Field(default=None, ge=64, le=8192)
    ubatch_size: int | None = Field(default=None, ge=32, le=8192)
    rope_scaling: Literal["auto", "none", "linear", "yarn"] | None = None
    rope_scale: float | None = Field(default=None, gt=0.0, le=32.0)
    rope_freq_base: float | None = Field(default=None, gt=0.0)
    yarn_orig_ctx: int | None = Field(default=None, ge=512, le=1_048_576)
    n_cpu_moe: int | None = Field(default=None, ge=0, le=512)
    enable_mmproj: bool | None = None
    mmproj_path: str | None = Field(default=None, max_length=4096)
    mmproj_offload: bool | None = None
    spec_type: (
        Literal[
            "none",
            "auto",
            "draft-mtp",
            "draft-dflash",
            "draft-dflash2",
            "draft-simple",
            "ngram-simple",
            "ngram-mod",
        ]
        | None
    ) = None
    draft_model_path: str | None = Field(default=None, max_length=4096)
    draft_gpu_layers: int | None = Field(default=None, ge=0, le=999)
    draft_max_tokens: int | None = Field(default=None, ge=1, le=64)

    @field_validator("max_tokens")
    @classmethod
    def _reject_zero_max_tokens(cls, value: int | None) -> int | None:
        if value == 0:
            raise ValueError("max_tokens must be >= 1, -1, or null for model maximum")
        return value


class TextMessage(WireModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=1_000_000)
    images: list[str] | None = None


class GenerationStatistics(WireModel):
    queue_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    execution_provider: str | None = None
    execution_model: str | None = None
    gpu_offloaded_layers: int | None = Field(default=None, ge=0)
    gpu_total_layers: int | None = Field(default=None, ge=0)
    gpu_offload_mode: str | None = Field(default=None, max_length=32)
    gpu_offload_reason: str | None = Field(default=None, max_length=160)
    execution_device: str | None = Field(default=None, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    fallback_reason: str | None = Field(default=None, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    output_tokens_source: Literal["engine", "estimate"] | None = None
    total_tokens: int | None = Field(default=None, ge=0)
    last_turn_input_tokens: int | None = Field(default=None, ge=0)
    last_turn_output_tokens: int | None = Field(default=None, ge=0)
    tokens_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    prompt_processing_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    prompt_tokens_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    ttft_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    first_answer_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    generation_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    total_task_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tool_execution_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    agent_steps: int | None = Field(default=None, ge=0)
    tool_calls: int | None = Field(default=None, ge=0)
    model_load_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    context_used_tokens: int | None = Field(default=None, ge=0)
    peak_context_used_tokens: int | None = Field(default=None, ge=0)
    context_limit_tokens: int | None = Field(default=None, ge=1)
    finish_reason: str | None = Field(default=None, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")


class TextChunk(GenerationStatistics):
    content: str = ""
    reasoning_content: str = ""
    tool_call_deltas: list[dict] | None = None


class EngineModel(WireModel):
    name: str
    size_bytes: int = 0
    quantization: str | None = None
    license: str | None = None
    capabilities: list[str] = Field(default_factory=list)
