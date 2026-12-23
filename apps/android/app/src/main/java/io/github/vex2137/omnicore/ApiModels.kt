package io.github.vex2137.omnicore

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

val WireJson = Json {
    ignoreUnknownKeys = true
    encodeDefaults = true
    explicitNulls = false
    coerceInputValues = true
}

@Serializable
data class Conversation(
    val id: String,
    val title: String = "",
    val parameters: Parameters = Parameters(),
    @SerialName("model_id") val modelId: String? = null,
    @SerialName("created_at") val createdAt: String? = null,
    @SerialName("updated_at") val updatedAt: String? = null,
    @SerialName("last_message_preview") val lastMessagePreview: String? = null,
)

@Serializable
data class Message(
    val id: String = "",
    val role: String,
    val content: String,
    @SerialName("model_name") val modelName: String? = null,
    @SerialName("reasoning_content") val reasoningContent: String = "",
    val statistics: GenerationStatistics? = null,
    val status: String = "completed",
    @SerialName("generation_id") val generationId: String? = null,
    @SerialName("error_code") val errorCode: String? = null,
)

@Serializable
data class ModelInfo(
    val id: String,
    val name: String,
    val backend: String,
    val format: String = "",
    @SerialName("size_bytes") val sizeBytes: Long = 0,
    val quantization: String? = null,
    val license: String? = null,
    val compatibility: String = "unverified",
    val architecture: String? = null,
    @SerialName("context_length") val contextLength: Int? = null,
)

@Serializable
data class Resources(
    @SerialName("ram_bytes") val ram: Long? = null,
    @SerialName("vram_bytes") val vram: Long? = null,
)

@Serializable
data class EngineInfo(
    val id: String,
    val version: String? = null,
    val available: Boolean,
    val capabilities: List<String> = emptyList(),
    val resources: Resources = Resources(),
)

@Serializable
data class VulkanCapabilityInfo(
    val supported: Boolean = false,
    val apiVersion: String? = null,
    val hardwareLevel: Int? = null,
    val deviceName: String? = null,
    val vendor: String? = null,
    val reportedHeapMiB: Long? = null,
    val unifiedMemory: Boolean = true,
    val offloadSupported: Boolean = false,
    val activeLayers: Int = 0,
    val fallbackReason: String? = null,
    val diagnosticSummary: String? = null,
)

@Serializable
data class EngineDiagnostic(
    val info: EngineInfo,
    @SerialName("gpu_devices") val gpuDevices: List<String> = emptyList(),
    val vulkan: VulkanCapabilityInfo? = null,
)

@Serializable
data class Parameters(
    val temperature: Double = 0.7,
    @SerialName("top_p") val topP: Double = 0.9,
    @SerialName("max_tokens") val maxTokens: Int? = 256,
    @SerialName("context_size") val context: Int = 2048,
    @SerialName("system_prompt") val systemPrompt: String = "",
    @SerialName("top_k") val topK: Int = 40,
    @SerialName("repeat_penalty") val repeatPenalty: Double = 1.1,
    val seed: Int = 0,
    @SerialName("gpu_layers") val gpuLayers: Int = 0,
    @SerialName("gpu_offload_mode") val gpuOffloadMode: String? = null,
    val device: String = "cpu",
    val thinking: Boolean = false,
    @SerialName("cache_type_k") val cacheTypeK: String = "f16",
    @SerialName("cache_type_v") val cacheTypeV: String = "f16",
)

@Serializable
data class GenerationStatistics(
    @SerialName("gpu_offloaded_layers") val gpuOffloadedLayers: Int? = null,
    @SerialName("execution_device") val executionDevice: String? = null,
    @SerialName("fallback_reason") val fallbackReason: String? = null,
    @SerialName("input_tokens") val inputTokens: Int? = null,
    @SerialName("output_tokens") val outputTokens: Int? = null,
    @SerialName("ttft_seconds") val ttftSeconds: Double? = null,
    @SerialName("first_answer_seconds") val firstAnswerSeconds: Double? = null,
    @SerialName("generation_seconds") val generationSeconds: Double? = null,
    @SerialName("model_load_seconds") val modelLoadSeconds: Double? = null,
    @SerialName("context_used_tokens") val contextUsedTokens: Int? = null,
    @SerialName("context_limit_tokens") val contextLimitTokens: Int? = null,
    @SerialName("finish_reason") val finishReason: String? = null,
    @SerialName("tokens_per_second") val tokensPerSecond: Double? = null,
    @SerialName("output_tokens_source") val outputTokensSource: String? = null,
)

@Serializable
data class Generation(
    val id: String,
    @SerialName("conversation_id") val conversationId: String,
    val state: String,
    val content: String = "",
    val sequence: Long = 0,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("tokens_per_second") val tokensPerSecond: Double? = null,
    @SerialName("gpu_offloaded_layers") val gpuOffloadedLayers: Int? = null,
    @SerialName("execution_device") val executionDevice: String? = null,
    @SerialName("fallback_reason") val fallbackReason: String? = null,
    @SerialName("model_name") val modelName: String? = null,
    @SerialName("reasoning_content") val reasoningContent: String = "",
    @SerialName("input_tokens") val inputTokens: Int? = null,
    @SerialName("output_tokens") val outputTokens: Int? = null,
    @SerialName("ttft_seconds") val ttftSeconds: Double? = null,
    @SerialName("first_answer_seconds") val firstAnswerSeconds: Double? = null,
    @SerialName("generation_seconds") val generationSeconds: Double? = null,
    @SerialName("model_load_seconds") val modelLoadSeconds: Double? = null,
    @SerialName("context_used_tokens") val contextUsedTokens: Int? = null,
    @SerialName("context_limit_tokens") val contextLimitTokens: Int? = null,
    @SerialName("finish_reason") val finishReason: String? = null,
    @SerialName("output_tokens_source") val outputTokensSource: String? = null,
) {
    fun statistics() =
        GenerationStatistics(
            gpuOffloadedLayers,
            executionDevice,
            fallbackReason,
            inputTokens,
            outputTokens,
            ttftSeconds,
            firstAnswerSeconds,
            generationSeconds,
            modelLoadSeconds,
            contextUsedTokens,
            contextLimitTokens,
            finishReason,
            tokensPerSecond,
            outputTokensSource,
        )

    val terminal: Boolean
        get() = state in setOf("completed", "cancelled", "failed", "interrupted")
}

@Serializable
data class CreateConversation(
    val title: String,
    val parameters: Parameters? = null,
    @SerialName("model_id") val modelId: String? = null,
)

@Serializable data class RenameConversation(val title: String)

@Serializable data class ModelSelection(@SerialName("model_id") val modelId: String)

@Serializable
data class GenerationRequest(
    val content: String,
    @SerialName("request_key") val requestKey: String,
    @SerialName("model_id") val modelId: String,
    val parameters: Parameters? = null,
)

@Serializable data class ModelImport(val path: String)

@Serializable data class ModelDelete(@SerialName("delete_file") val deleteFile: Boolean = false)

fun acceptSnapshot(previous: Generation?, next: Generation): Boolean =
    previous == null ||
        previous.id != next.id ||
        (next.sequence >= previous.sequence && (!previous.terminal || next.terminal))

@Serializable data class ParameterSelection(val parameters: Parameters)

@Serializable
data class Health(
    val status: String,
    val version: String = "",
    @SerialName("database_version") val databaseVersion: Int = 0,
)

@Serializable
data class HubRepository(@SerialName("repository") val id: String, val license: String? = null)

@Serializable
data class RemoteFile(
    val repository: String,
    val revision: String,
    val filename: String,
    @SerialName("size_bytes") val sizeBytes: Long,
    val license: String? = null,
    val sha256: String? = null,
)

@Serializable
data class Download(
    val id: String,
    val source: RemoteFile,
    val state: String,
    val percent: Double = 0.0,
    @SerialName("received_bytes") val receivedBytes: Long = 0,
    val path: String? = null,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("integrity_verified") val integrityVerified: Boolean = false,
)

@Serializable
data class DownloadRequest(
    val repository: String,
    val filename: String,
    val revision: String,
    @SerialName("expected_size") val expectedSize: Long,
    val confirmed: Boolean = true,
)

@Serializable
data class DiagnosticJob(
    val id: String,
    val state: String,
    @SerialName("error_code") val errorCode: String? = null,
)

@Serializable
data class Diagnostics(@SerialName("generations") val jobs: List<DiagnosticJob> = emptyList())

@Serializable
data class AudioBackendStatusDto(
    val id: String,
    val kind: String = "external",
    @SerialName("uses_local_gpu") val usesLocalGpu: Boolean = false,
    val available: Boolean = false,
    @SerialName("supported_modes") val supportedModes: List<String>? = null,
    val version: String? = null,
    val endpoint: String? = null,
    @SerialName("api_style") val apiStyle: String? = null,
    @SerialName("active_device") val activeDevice: String? = null,
    @SerialName("memory_mode") val memoryMode: String? = null,
    @SerialName("gpu_name") val gpuName: String? = null,
    @SerialName("vram_free_gb") val vramFreeGb: Double? = null,
    @SerialName("process_rss_gb") val processRssGb: Double? = null,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("error_detail") val errorDetail: String? = null,
)

@Serializable
data class AudioCapabilitiesDto(
    @SerialName("default_backend") val defaultBackend: String? = null,
    val modes: List<String> = emptyList(),
    val formats: List<String> = emptyList(),
    @SerialName("ffmpeg_available") val ffmpegAvailable: Boolean = false,
    @SerialName("max_duration_seconds") val maxDurationSeconds: Double = 300.0,
    val backends: List<AudioBackendStatusDto> = emptyList(),
)

@Serializable
data class AudioExternalConfigDto(
    @SerialName("external_url") val externalUrl: String? = null,
    @SerialName("api_style") val apiStyle: String = "auto",
    @SerialName("allow_private_network") val allowPrivateNetwork: Boolean = false,
    val source: String = "none",
    @SerialName("env_external_url") val envExternalUrl: String? = null,
    val status: AudioBackendStatusDto? = null,
)

@Serializable
data class AudioExternalConfigUpdateDto(
    @SerialName("external_url") val externalUrl: String? = null,
    @SerialName("api_style") val apiStyle: String = "auto",
    @SerialName("allow_private_network") val allowPrivateNetwork: Boolean = false,
    @SerialName("reset_to_env") val resetToEnv: Boolean = false,
)

@Serializable
data class AudioParametersDto(
    val mode: String = "tts",
    val prompt: String = "",
    @SerialName("duration_seconds") val durationSeconds: Double = 30.0,
    @SerialName("output_format") val outputFormat: String = "wav",
)

@Serializable
data class AudioGenerationRequestDto(
    val mode: String = "music",
    val prompt: String,
    @SerialName("duration_seconds") val durationSeconds: Double = 30.0,
    @SerialName("output_format") val outputFormat: String = "wav",
    @SerialName("backend_id") val backendId: String? = null,
)

@Serializable
data class AudioJobDto(
    val id: String,
    val mode: String = "music",
    @SerialName("backend_id") val backendId: String = "",
    val state: String = "queued",
    val phase: String = "queued",
    @SerialName("phase_detail") val phaseDetail: String? = null,
    val parameters: AudioParametersDto = AudioParametersDto(),
    val progress: Double = 0.0,
    @SerialName("elapsed_seconds") val elapsedSeconds: Double = 0.0,
    @SerialName("output_format") val outputFormat: String? = null,
    @SerialName("duration_seconds") val durationSeconds: Double? = null,
    @SerialName("error_code") val errorCode: String? = null,
    @SerialName("error_detail") val errorDetail: String? = null,
    @SerialName("created_at") val createdAt: String = "",
)

private val DEFAULT_UNTITLED_NAMES =
    setOf("", "new conversation", "nowa rozmowa", "new chat", "nowy czat")

fun isDefaultConversationTitle(title: String?): Boolean =
    (title ?: "").trim().lowercase() in DEFAULT_UNTITLED_NAMES

fun deriveConversationTitle(firstPrompt: String, maxChars: Int = 44): String {
    val clean =
        firstPrompt
            .lineSequence()
            .map { it.trim() }
            .firstOrNull { it.isNotEmpty() }
            .orEmpty()
            .replace(Regex("\\s+"), " ")
            .trim()
    if (clean.isEmpty()) return ""
    return if (clean.length <= maxChars) clean else clean.take(maxChars - 1).trimEnd() + "…"
}

fun formatEngineBadge(backendId: String): String =
    when (backendId.lowercase()) {
        "llama.cpp-android" -> "llama.cpp"
        "llama-server", "llama.cpp" -> "llama.cpp"
        "ollama" -> "Ollama"
        else -> backendId
    }

fun formatEngineSubtitle(backendId: String): String =
    when (backendId.lowercase()) {
        "llama.cpp-android" -> "Android"
        else -> ""
    }

private val VALID_KV_CACHE_TYPES = setOf("f16", "q8_0", "q4_0")
private val VALID_GPU_OFFLOAD_MODES = setOf("auto", "max", "manual", "cpu")

fun Parameters.valid(): Boolean =
    temperature.isFinite() &&
        temperature in 0.0..2.0 &&
        topP.isFinite() &&
        topP > 0 &&
        topP <= 1 &&
        (maxTokens == null || maxTokens == -1 || maxTokens in 1..1_048_576) &&
        context in 128..1_048_576 &&
        systemPrompt.length <= 16384 &&
        cacheTypeK in VALID_KV_CACHE_TYPES &&
        cacheTypeV in VALID_KV_CACHE_TYPES &&
        (gpuOffloadMode == null || gpuOffloadMode in VALID_GPU_OFFLOAD_MODES)
