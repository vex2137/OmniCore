package io.github.vex2137.omnicore

import android.content.Context
import android.os.Build
import java.io.BufferedReader
import java.io.File
import java.io.InputStreamReader
import java.net.InetAddress
import java.net.ServerSocket
import java.nio.file.Files
import java.nio.file.Paths
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicLong
import java.util.regex.Pattern
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

data class VulkanDeviceInfo(
    val id: String,
    val name: String,
    val vendor: String,
    val heapMiB: Long? = null,
)

data class LocalEngineSnapshot(
    val available: Boolean,
    val loaded: Boolean,
    val loadedModelId: String? = null,
    val loadedModelName: String? = null,
    val backend: String = "cpu-native",
    val gpuActive: Boolean = false,
    val offloadedLayers: Int = 0,
    val deviceName: String? = null,
    val deviceVendor: String? = null,
    val reportedHeapMiB: Long? = null,
    val vulkanApiVersion: String? = null,
    val vulkanHardwareLevel: Int? = null,
    val gpuDevices: List<String> = emptyList(),
    val fallbackReason: String? = null,
    val ramBytes: Long? = null,
    val loadSeconds: Double? = null,
    val gpuDiagnosticSummary: String? = null,
)

data class LocalGenerationResult(
    val content: String,
    val reasoning: String,
    val finishReason: String,
    val inputTokens: Int?,
    val outputTokens: Int?,
    val ttftSeconds: Double?,
    val firstAnswerSeconds: Double?,
    val generationSeconds: Double,
    val tokensPerSecond: Double?,
    val contextUsedTokens: Int?,
    val contextLimitTokens: Int,
    val gpuOffloadedLayers: Int,
    val executionDevice: String,
    val fallbackReason: String?,
)

class CancelledGenerationFailure(val partial: LocalGenerationResult) : ApiFailure("cancelled")

/**
 * Splits inline `<think>...</think>` blocks emitted inside `delta.content` across arbitrary
 * streaming chunk boundaries so reasoning models never leak raw tags into the answer stream.
 */
internal class StreamingThinkSplitter {
    private val pending = StringBuilder()
    private var inThink = false

    fun push(delta: String): Pair<String, String> {
        if (delta.isEmpty()) return "" to ""
        pending.append(delta)
        val contentOut = StringBuilder()
        val reasoningOut = StringBuilder()
        while (pending.isNotEmpty()) {
            if (!inThink) {
                val idx = pending.indexOf(OPEN_TAG)
                if (idx >= 0) {
                    if (idx > 0) contentOut.append(pending, 0, idx)
                    pending.delete(0, idx + OPEN_TAG.length)
                    inThink = true
                } else {
                    val hold = partialSuffixLength(pending, OPEN_TAG)
                    val safeLen = pending.length - hold
                    if (safeLen > 0) {
                        contentOut.append(pending, 0, safeLen)
                        pending.delete(0, safeLen)
                    }
                    break
                }
            } else {
                val idx = pending.indexOf(CLOSE_TAG)
                if (idx >= 0) {
                    if (idx > 0) reasoningOut.append(pending, 0, idx)
                    pending.delete(0, idx + CLOSE_TAG.length)
                    inThink = false
                } else {
                    val hold = partialSuffixLength(pending, CLOSE_TAG)
                    val safeLen = pending.length - hold
                    if (safeLen > 0) {
                        reasoningOut.append(pending, 0, safeLen)
                        pending.delete(0, safeLen)
                    }
                    break
                }
            }
        }
        return contentOut.toString() to reasoningOut.toString()
    }

    fun flush(): Pair<String, String> {
        if (pending.isEmpty()) return "" to ""
        val rest = pending.toString()
        pending.setLength(0)
        return if (inThink) "" to rest else rest to ""
    }

    private fun partialSuffixLength(buf: CharSequence, tag: String): Int {
        val maxLen = minOf(buf.length, tag.length - 1)
        for (len in maxLen downTo 1) {
            var matched = true
            val start = buf.length - len
            for (i in 0 until len) {
                if (buf[start + i] != tag[i]) {
                    matched = false
                    break
                }
            }
            if (matched) return len
        }
        return 0
    }

    companion object {
        private const val OPEN_TAG = "<think>"
        private const val CLOSE_TAG = "</think>"
    }
}

/**
 * Manages the pinned on-device llama-server binary (arm64 CPU + Vulkan).
 * Bound strictly to 127.0.0.1 with an ephemeral per-launch API key.
 */
class LocalLlamaEngine(
    private val binaryProvider: () -> File,
    private val sdkLevel: Int = Build.VERSION.SDK_INT,
    private val cpuThreads: Int = Runtime.getRuntime().availableProcessors().coerceIn(1, 4),
    private val vulkanApiVersion: String? = null,
    private val vulkanHardwareLevel: Int? = null,
) {
    constructor(context: Context) : this(
        binaryProvider = {
            File(context.applicationInfo.nativeLibraryDir, "libomnicore_llama.so")
        },
        sdkLevel = Build.VERSION.SDK_INT,
        vulkanApiVersion = readVulkanApiVersion(context),
        vulkanHardwareLevel = readVulkanHardwareLevel(context),
    )

    private val epoch = AtomicLong(0)
    private val lock = Any()
    private val logLock = Any()

    private val httpClient =
        OkHttpClient.Builder()
            .connectTimeout(2, TimeUnit.SECONDS)
            .readTimeout(180, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .followRedirects(false)
            .followSslRedirects(false)
            .build()

    @Volatile private var process: Process? = null
    @Volatile private var probeProcess: Process? = null
    @Volatile private var activeCall: Call? = null

    private var loadedModelId: String? = null
    private var loadedModelPath: String? = null
    private var loadedModelName: String? = null
    private var loadedContext: Int = 2048
    private var loadedLayerTarget: Int = 0
    private var loadedCacheTypeK: String = "f16"
    private var loadedCacheTypeV: String = "f16"
    private var apiKey: String = ""
    private var endpoint: String = ""
    private var gpuMode: Boolean = false
    private var gpuConfirmed: Boolean = false
    @Volatile private var offloadedLayers: Int = 0
    private var deviceName: String? = null
    private var deviceVendor: String? = null
    private var reportedHeapMiB: Long? = null
    private var fallbackReason: String? = null
    private var loadSeconds: Double? = null
    private val logBuffer = ArrayDeque<String>()
    private var logChars: Int = 0
    private var gpuDiagnostics: GpuDiagnostics? = null
    private var probedDevices: List<VulkanDeviceInfo> = emptyList()

    fun isBinaryAvailable(): Boolean = binaryProvider().isFile && sdkLevel >= 28

    fun snapshot(): LocalEngineSnapshot {
        val p = process
        val alive = p != null && p.isAlive && loadedModelId != null
        val firstDev = probedDevices.firstOrNull()
        return LocalEngineSnapshot(
            available = isBinaryAvailable(),
            loaded = alive,
            loadedModelId = if (alive) loadedModelId else null,
            loadedModelName = if (alive) loadedModelName else null,
            backend = if (gpuMode) "vulkan" else "cpu-native",
            gpuActive = alive && gpuConfirmed,
            offloadedLayers = if (alive) offloadedLayers else 0,
            deviceName = deviceName ?: firstDev?.name,
            deviceVendor = deviceVendor ?: firstDev?.vendor,
            reportedHeapMiB = reportedHeapMiB ?: firstDev?.heapMiB,
            vulkanApiVersion = vulkanApiVersion,
            vulkanHardwareLevel = vulkanHardwareLevel,
            gpuDevices = probedDevices.map { "${it.id}: ${it.name}" },
            fallbackReason = fallbackReason,
            ramBytes = if (alive) readProcessRssBytes(p) else null,
            loadSeconds = loadSeconds,
            gpuDiagnosticSummary = gpuDiagnostics?.summary(),
        )
    }

    fun probeVulkanDevices(): List<String> {
        if (!isBinaryAvailable()) return emptyList()
        val version = epoch.get()
        return runCatching {
            val output = runProbe(version)
            probedDevices = parseVulkanDeviceInfos(output)
            probedDevices.map { "${it.id}: ${it.name}" }
        }.getOrElse { emptyList() }
    }

    fun prepare(
        modelId: String,
        modelName: String,
        modelFile: File,
        contextSize: Int,
        devicePreference: String,
        gpuLayers: Int,
        cacheTypeK: String = "f16",
        cacheTypeV: String = "f16",
        onLoading: (() -> Unit)? = null,
    ) {
        synchronized(lock) {
            val version = epoch.get()
            val alive = process?.isAlive == true
            val normalizedMode = normalizeMode(devicePreference)
            val targetGpuLayers =
                if (normalizedMode == "cpu") 0 else gpuLayers.takeIf { it > 0 } ?: 99
            if (
                alive &&
                    loadedModelId == modelId &&
                    loadedModelPath == modelFile.absolutePath &&
                    loadedContext == contextSize &&
                    loadedLayerTarget == targetGpuLayers &&
                    loadedCacheTypeK == cacheTypeK &&
                    loadedCacheTypeV == cacheTypeV &&
                    ((normalizedMode == "cpu" && !gpuMode) || (normalizedMode != "cpu" && gpuMode))
            ) {
                return
            }
            if (!isBinaryAvailable()) throw ApiFailure("engine_unavailable")
            if (!modelFile.isFile) throw ApiFailure("model_not_found")
            onLoading?.invoke()
            fallbackReason = null

            if (normalizedMode != "cpu") {
                val diag = GpuDiagnostics(targetGpuLayers, contextSize)
                gpuDiagnostics = diag
                try {
                    val output = runProbe(version, diag)
                    probedDevices = parseVulkanDeviceInfos(output)
                    val chosen = probedDevices.firstOrNull()
                    if (chosen == null) {
                        fallbackReason = "no-compatible-gpu"
                        diag.fail(ApiFailure("gpu_unavailable"), null)
                    } else {
                        deviceName = chosen.name
                        deviceVendor = chosen.vendor
                        reportedHeapMiB = chosen.heapMiB
                        diag.selected(chosen.id)
                        startServer(
                            modelId = modelId,
                            modelName = modelName,
                            modelFile = modelFile,
                            contextSize = contextSize,
                            vulkanDevice = chosen.id,
                            gpuLayers = targetGpuLayers,
                            cacheTypeK = cacheTypeK,
                            cacheTypeV = cacheTypeV,
                            version = version,
                            diag = diag,
                        )
                        return
                    }
                } catch (e: Exception) {
                    checkEpoch(version)
                    val exit = process?.let { if (it.isAlive) null else it.exitValue() }
                    diag.fail(e, exit)
                    stopProcess()
                    // Structural model errors must never silently retry or be masked as GPU failures.
                    if (
                        e is ApiFailure &&
                            e.code in
                            setOf(
                                "unsupported_architecture",
                                "unsupported_quantization",
                                "missing_tokenizer",
                                "invalid_gguf",
                                "incomplete_gguf",
                            )
                    ) {
                        throw e
                    }
                    fallbackReason = diag.fallbackReason()
                }
                if (normalizedMode == "gpu") throw ApiFailure("gpu_unavailable")
            }

            startServer(
                modelId = modelId,
                modelName = modelName,
                modelFile = modelFile,
                contextSize = contextSize,
                vulkanDevice = null,
                gpuLayers = 0,
                cacheTypeK = cacheTypeK,
                cacheTypeV = cacheTypeV,
                version = version,
                diag = null,
            )
        }
    }

    fun streamChat(
        modelId: String,
        modelName: String,
        modelFile: File,
        messages: List<Pair<String, String>>,
        parameters: Parameters,
        onState: (String) -> Unit = {},
        onStart: () -> Unit = {},
        onDelta: (content: String, reasoning: String, tokensPerSecond: Double?) -> Unit,
    ): LocalGenerationResult {
        val version = epoch.get()
        onStart()
        checkEpoch(version)
        prepare(
            modelId = modelId,
            modelName = modelName,
            modelFile = modelFile,
            contextSize = parameters.context,
            devicePreference = parameters.device,
            gpuLayers = parameters.gpuLayers,
            cacheTypeK = parameters.cacheTypeK,
            cacheTypeV = parameters.cacheTypeV,
            onLoading = { onState("loading") },
        )
        checkEpoch(version)
        onState("running")
        return try {
            executeChatStream(messages, parameters, version, onDelta)
        } catch (e: Exception) {
            if (e is CancelledGenerationFailure) throw e
            checkEpoch(version)
            val normalizedMode = normalizeMode(parameters.device)
            if (!gpuMode || normalizedMode == "gpu") throw e
            if (e is ApiFailure && e.code in setOf("context_limit_exceeded", "empty_response", "reasoning_limit_reached")) {
                throw e
            }
            // Safe GPU-to-CPU fallback when Vulkan inference fails before completing.
            onState("loading")
            synchronized(lock) {
                gpuDiagnostics?.recordStage("inference")
                gpuDiagnostics?.fail(
                    e,
                    process?.let { if (it.isAlive) null else it.exitValue() },
                )
                stopProcess()
                fallbackReason = "gpu-inference-failed"
                startServer(
                    modelId = modelId,
                    modelName = modelName,
                    modelFile = modelFile,
                    contextSize = parameters.context,
                    vulkanDevice = null,
                    gpuLayers = 0,
                    cacheTypeK = parameters.cacheTypeK,
                    cacheTypeV = parameters.cacheTypeV,
                    version = version,
                    diag = null,
                )
            }
            onState("running")
            executeChatStream(messages, parameters, version, onDelta)
        }
    }

    fun cancelGeneration() {
        epoch.incrementAndGet()
        activeCall?.cancel()
    }

    fun unload() {
        epoch.incrementAndGet()
        activeCall?.cancel()
        synchronized(lock) { stopProcess() }
    }

    fun close() {
        epoch.incrementAndGet()
        activeCall?.cancel()
        httpClient.dispatcher.cancelAll()
        httpClient.connectionPool.evictAll()
        probeProcess?.destroy()
        synchronized(lock) { stopProcess() }
    }

    private fun executeChatStream(
        messages: List<Pair<String, String>>,
        parameters: Parameters,
        version: Long,
        onDelta: (content: String, reasoning: String, tokensPerSecond: Double?) -> Unit,
    ): LocalGenerationResult {
        val payload =
            buildJsonObject {
                    put(
                        "messages",
                        buildJsonArray {
                            messages.forEach { (role, text) ->
                                add(
                                    buildJsonObject {
                                        put("role", role)
                                        put("content", text)
                                    }
                                )
                            }
                        },
                    )
                    parameters.maxTokens?.takeIf { it > 0 }?.let { put("max_tokens", it) }
                    put("temperature", parameters.temperature)
                    put("top_p", parameters.topP)
                    put("top_k", parameters.topK)
                    put("repeat_penalty", parameters.repeatPenalty)
                    if (parameters.seed > 0) put("seed", parameters.seed)
                    put("stream", true)
                    put("stream_options", buildJsonObject { put("include_usage", true) })
                    put(
                        "chat_template_kwargs",
                        buildJsonObject { put("enable_thinking", parameters.thinking) },
                    )
                    put("reasoning_format", "deepseek")
                    if (!parameters.thinking) put("reasoning_effort", "none")
                }
                .toString()

        val request =
            Request.Builder()
                .url("$endpoint/v1/chat/completions")
                .header("Authorization", "Bearer $apiKey")
                .header("Accept", "text/event-stream")
                .header("Cache-Control", "no-cache")
                .post(payload.toRequestBody(JSON_MEDIA_TYPE))
                .build()
        val call = httpClient.newCall(request)
        activeCall = call

        val startedNs = System.nanoTime()
        var lastEmitNs = 0L
        var emittedAnswer = false
        var dirty = false
        var ttftSeconds: Double? = null
        var firstAnswerSeconds: Double? = null
        val contentBuf = StringBuilder()
        val reasoningBuf = StringBuilder()
        val thinkSplitter = StreamingThinkSplitter()
        var streamedChunks = 0
        var finishReason = "stop"
        var usageObj: JsonObject? = null
        var timingsObj: JsonObject? = null

        fun flushSplitter() {
            val (tailContent, tailReasoning) = thinkSplitter.flush()
            if (tailContent.isNotEmpty()) {
                contentBuf.append(tailContent)
                dirty = true
            }
            if (tailReasoning.isNotEmpty()) {
                reasoningBuf.append(tailReasoning)
                dirty = true
            }
        }

        fun snapshotResult(finalFinishReason: String): LocalGenerationResult {
            val totalSeconds = ((System.nanoTime() - startedNs) / 1e9).coerceAtLeast(0.001)
            val inputTokens =
                usageObj?.get("prompt_tokens")?.jsonPrimitive?.intOrNull
                    ?: timingsObj?.get("prompt_n")?.jsonPrimitive?.intOrNull
            val rawOutputTokens =
                usageObj?.get("completion_tokens")?.jsonPrimitive?.intOrNull
                    ?: timingsObj?.get("predicted_n")?.jsonPrimitive?.intOrNull
            val effectiveOutputTokens = rawOutputTokens ?: streamedChunks.takeIf { it > 0 }
            val predictedPerSec =
                timingsObj?.get("predicted_per_second")?.jsonPrimitive?.doubleOrNull
                    ?: effectiveOutputTokens?.let { it / totalSeconds }
            val confirmedGpu = gpuMode && offloadedLayers > 0 && (effectiveOutputTokens ?: 0) > 0
            if (confirmedGpu) {
                gpuConfirmed = true
                gpuDiagnostics?.confirmed()
            }
            return LocalGenerationResult(
                content = contentBuf.toString(),
                reasoning = reasoningBuf.toString(),
                finishReason = finalFinishReason,
                inputTokens = inputTokens,
                outputTokens = effectiveOutputTokens,
                ttftSeconds = ttftSeconds,
                firstAnswerSeconds = firstAnswerSeconds,
                generationSeconds = totalSeconds,
                tokensPerSecond = predictedPerSec,
                contextUsedTokens =
                    if (inputTokens != null && effectiveOutputTokens != null) {
                        inputTokens + effectiveOutputTokens
                    } else null,
                contextLimitTokens = loadedContext,
                gpuOffloadedLayers = if (confirmedGpu || (gpuMode && offloadedLayers > 0)) offloadedLayers else 0,
                executionDevice = if (confirmedGpu || (gpuMode && offloadedLayers > 0)) (deviceName ?: "Vulkan") else "CPU",
                fallbackReason = fallbackReason,
            )
        }

        try {
            call.execute().use { response ->
                if (!response.isSuccessful) {
                    val errText = runCatching { response.body?.string().orEmpty() }.getOrDefault("")
                    throw ApiFailure(classifyHttpError(errText))
                }
                val source = response.body?.source() ?: throw ApiFailure("empty_response")
                while (true) {
                    val line = source.readUtf8Line() ?: break
                    checkEpoch(version)
                    if (!line.startsWith("data:")) continue
                    val raw = line.substring(5).trim()
                    if (raw == "[DONE]") break
                    if (raw.isEmpty()) continue
                    val chunk = WireJson.parseToJsonElement(raw).jsonObject
                    val choices = chunk["choices"]?.jsonArray
                    if (choices != null && choices.isNotEmpty()) {
                        val choice = choices[0].jsonObject
                        val delta = choice["delta"]?.jsonObject
                        if (delta != null) {
                            val rDelta =
                                delta["reasoning_content"]?.jsonPrimitive?.contentOrNull.orEmpty()
                            val rawCDelta =
                                delta["content"]?.jsonPrimitive?.contentOrNull.orEmpty()
                            val (cDelta, inlineRDelta) = thinkSplitter.push(rawCDelta)
                            val totalRDelta =
                                if (inlineRDelta.isEmpty()) rDelta
                                else if (rDelta.isEmpty()) inlineRDelta
                                else rDelta + inlineRDelta
                            if (totalRDelta.isNotEmpty() || cDelta.isNotEmpty()) {
                                streamedChunks++
                                val nowNs = System.nanoTime()
                                val elapsed = (nowNs - startedNs) / 1e9
                                if (ttftSeconds == null) ttftSeconds = elapsed
                                if (cDelta.isNotEmpty() && firstAnswerSeconds == null) {
                                    firstAnswerSeconds = elapsed
                                }
                                if (totalRDelta.isNotEmpty()) reasoningBuf.append(totalRDelta)
                                if (cDelta.isNotEmpty()) contentBuf.append(cDelta)
                                dirty = true

                                val firstVisible = lastEmitNs == 0L
                                val firstAnswerToken = cDelta.isNotEmpty() && !emittedAnswer
                                val intervalReached = (nowNs - lastEmitNs) >= STREAM_EMIT_INTERVAL_NS
                                if (firstVisible || firstAnswerToken || intervalReached) {
                                    if (cDelta.isNotEmpty()) emittedAnswer = true
                                    lastEmitNs = nowNs
                                    dirty = false
                                    val liveTps =
                                        if (streamedChunks >= 2 && elapsed >= 0.05) {
                                            streamedChunks / elapsed
                                        } else null
                                    onDelta(contentBuf.toString(), reasoningBuf.toString(), liveTps)
                                }
                            }
                        }
                        choice["finish_reason"]?.jsonPrimitive?.contentOrNull?.let {
                            if (it != "null") finishReason = it
                        }
                    }
                    chunk["usage"]?.let { if (it is JsonObject) usageObj = it }
                    chunk["timings"]?.let { if (it is JsonObject) timingsObj = it }
                }
            }
            flushSplitter()
            if (dirty) {
                val elapsed = ((System.nanoTime() - startedNs) / 1e9).coerceAtLeast(0.001)
                val liveTps = if (streamedChunks >= 2) streamedChunks / elapsed else null
                onDelta(contentBuf.toString(), reasoningBuf.toString(), liveTps)
            }
            if (contentBuf.isEmpty()) {
                if (reasoningBuf.isNotEmpty() && finishReason == "length") {
                    throw ApiFailure("reasoning_limit_reached")
                }
                throw ApiFailure("empty_response")
            }
            return snapshotResult(finishReason)
        } catch (e: Exception) {
            flushSplitter()
            if (epoch.get() != version || (e is ApiFailure && e.code == "cancelled")) {
                throw CancelledGenerationFailure(snapshotResult("cancelled"))
            }
            throw e
        } finally {
            if (activeCall === call) activeCall = null
        }
    }

    private fun appendLogLine(line: String) {
        synchronized(logLock) {
            logBuffer.addLast(line)
            logChars += line.length + 1
            while (logChars > MAX_LOG_CHARS && logBuffer.isNotEmpty()) {
                logChars -= logBuffer.removeFirst().length + 1
            }
        }
    }

    private fun readLogBuffer(): String =
        synchronized(logLock) { logBuffer.joinToString("\n") }

    private fun clearLogBuffer() {
        synchronized(logLock) {
            logBuffer.clear()
            logChars = 0
        }
    }

    private fun startServer(
        modelId: String,
        modelName: String,
        modelFile: File,
        contextSize: Int,
        vulkanDevice: String?,
        gpuLayers: Int,
        cacheTypeK: String,
        cacheTypeV: String,
        version: Long,
        diag: GpuDiagnostics?,
    ) {
        stopProcess()
        checkEpoch(version)
        val binary = binaryProvider()
        if (!binary.isFile) throw ApiFailure("engine_unavailable")

        val port = ServerSocket(0, 0, InetAddress.getByName("127.0.0.1")).use { it.localPort }
        apiKey = UUID.randomUUID().toString().replace("-", "")
        endpoint = "http://127.0.0.1:$port"
        offloadedLayers = 0
        clearLogBuffer()
        val startedNs = System.nanoTime()

        val batchSize = minOf(512, contextSize).coerceAtLeast(64)
        val ubatchSize = minOf(256, batchSize).coerceAtLeast(32)
        val args =
            buildList {
                add(binary.absolutePath)
                add("--host"); add("127.0.0.1")
                add("--port"); add(port.toString())
                add("--api-key"); add(apiKey)
                add("--model"); add(modelFile.absolutePath)
                add("--ctx-size"); add(contextSize.toString())
                add("--parallel"); add("1")
                add("--threads"); add(cpuThreads.toString())
                add("--batch-size"); add(batchSize.toString())
                add("--ubatch-size"); add(ubatchSize.toString())
                add("--no-webui")
                add("-lv"); add("2")
                add("--n-gpu-layers"); add(if (vulkanDevice == null) "0" else gpuLayers.toString())
                add("--device"); add(vulkanDevice ?: "none")
                add("--jinja")
                if (cacheTypeK != "f16") {
                    add("--cache-type-k"); add(cacheTypeK)
                }
                if (cacheTypeV != "f16") {
                    add("--cache-type-v"); add(cacheTypeV)
                }
            }
        diag?.recordStage("process-start")
        val builder = ProcessBuilder(args).redirectErrorStream(true)
        binary.parent?.let { builder.environment()["LD_LIBRARY_PATH"] = it }
        val p = builder.start()
        process = p
        diag?.recordStage("native-startup")

        val reader =
            Thread {
                try {
                    BufferedReader(InputStreamReader(p.inputStream)).use { br ->
                        var line: String?
                        while (br.readLine().also { line = it } != null) {
                            val text = line!!
                            appendLogLine(text)
                            diag?.line(text)
                            val m = OFFLOAD_PATTERN.matcher(text)
                            if (m.find()) {
                                offloadedLayers = m.group(1)?.toIntOrNull() ?: offloadedLayers
                            }
                        }
                    }
                } catch (_: Exception) {
                }
            }
        reader.isDaemon = true
        reader.start()

        try {
            val deadline = System.nanoTime() + 120_000_000_000L
            var ready = false
            while (System.nanoTime() < deadline) {
                checkEpoch(version)
                if (!p.isAlive) throw ApiFailure("model_load_failed")
                if (probeHealth()) {
                    ready = true
                    break
                }
                Thread.sleep(100)
            }
            checkEpoch(version)
            if (!ready) throw ApiFailure("model_load_timeout")
            if (vulkanDevice != null && offloadedLayers < 1) throw ApiFailure("gpu_offload_failed")

            loadedModelId = modelId
            loadedModelPath = modelFile.absolutePath
            loadedModelName = modelName
            loadedContext = contextSize
            loadedLayerTarget = if (vulkanDevice == null) 0 else gpuLayers
            loadedCacheTypeK = cacheTypeK
            loadedCacheTypeV = cacheTypeV
            gpuMode = vulkanDevice != null
            gpuConfirmed = false
            loadSeconds = (System.nanoTime() - startedNs) / 1e9
            diag?.loaded(offloadedLayers)
        } catch (e: Exception) {
            if (!p.isAlive) reader.join(500)
            val detail = readLogBuffer()
            stopProcess()
            if (e is ApiFailure && e.code == "cancelled") throw e
            val classified = classifyStartupLog(detail)
            if (classified != null) throw ApiFailure(classified)
            throw e
        }
    }

    private fun probeHealth(): Boolean =
        runCatching {
            val req =
                Request.Builder()
                    .url("$endpoint/health")
                    .header("Authorization", "Bearer $apiKey")
                    .get()
                    .build()
            httpClient.newBuilder()
                .connectTimeout(500, TimeUnit.MILLISECONDS)
                .readTimeout(1000, TimeUnit.MILLISECONDS)
                .build()
                .newCall(req)
                .execute()
                .use { it.isSuccessful }
        }.getOrDefault(false)

    private fun runProbe(version: Long, diag: GpuDiagnostics? = null): String {
        val binary = binaryProvider()
        val builder = ProcessBuilder(binary.absolutePath, "--list-devices").redirectErrorStream(true)
        binary.parent?.let { builder.environment()["LD_LIBRARY_PATH"] = it }
        val p = builder.start()
        probeProcess = p
        val out = StringBuilder()
        val reader =
            Thread {
                try {
                    BufferedReader(InputStreamReader(p.inputStream)).use { br ->
                        var line: String?
                        while (br.readLine().also { line = it } != null) {
                            val text = line!!
                            synchronized(out) {
                                if (out.length < 32_000) out.append(text).append('\n')
                            }
                            diag?.line(text)
                        }
                    }
                } catch (_: Exception) {
                }
            }
        reader.start()
        try {
            if (!p.waitFor(10, TimeUnit.SECONDS)) throw ApiFailure("gpu_probe_timeout")
            reader.join(1000)
            checkEpoch(version)
            if (p.exitValue() != 0) throw ApiFailure("gpu_driver_failed")
            return synchronized(out) { out.toString() }
        } finally {
            killProcess(p)
            if (probeProcess === p) probeProcess = null
        }
    }

    private fun stopProcess() {
        val p = process
        loadedModelId = null
        loadedModelPath = null
        loadedModelName = null
        loadedLayerTarget = 0
        gpuMode = false
        gpuConfirmed = false
        offloadedLayers = 0
        killProcess(p)
        if (process === p) process = null
    }

    private fun killProcess(p: Process?) {
        if (p == null) return
        p.destroy()
        if (!p.waitFor(1500, TimeUnit.MILLISECONDS)) {
            p.destroyForcibly()
            p.waitFor(3000, TimeUnit.MILLISECONDS)
        }
    }

    private fun checkEpoch(expected: Long) {
        if (epoch.get() != expected) throw ApiFailure("cancelled")
    }

    private fun readProcessRssBytes(p: Process?): Long? {
        if (p == null) return null
        return runCatching {
            val pid = (p.javaClass.getMethod("pid").invoke(p) as Number).toLong()
            val lines = Files.readAllLines(Paths.get("/proc/$pid/status"))
            val vmRss = lines.firstOrNull { it.startsWith("VmRSS:") } ?: return null
            vmRss.replace(Regex("[^0-9]"), "").toLong() * 1024L
        }.getOrNull()
    }

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
        private const val STREAM_EMIT_INTERVAL_NS = 40_000_000L
        private const val MAX_LOG_CHARS = 32_000
        private val OFFLOAD_PATTERN = Pattern.compile("offloaded (\\d+)/\\d+ layers to GPU")
        private val VULKAN_DEVICE_PATTERN =
            Pattern.compile("(?m)^\\s*(Vulkan\\d+):\\s*(.+?)(?:\\s*\\((\\d+)\\s*MiB,\\s*(\\d+)\\s*MiB free\\))?\\s*$")
        private val SOFTWARE_RENDERER_RE =
            Regex("(?i).*(llvmpipe|lavapipe|swiftshader|software|cpu).*")

        fun normalizeMode(devicePreference: String): String =
            when {
                devicePreference.equals("cpu", ignoreCase = true) -> "cpu"
                devicePreference.equals("gpu", ignoreCase = true) ||
                    devicePreference.equals("cuda", ignoreCase = true) ||
                    devicePreference.equals("vulkan", ignoreCase = true) ||
                    devicePreference.startsWith("Vulkan", ignoreCase = true) -> "gpu"
                else -> "auto"
            }

        fun inferVendor(deviceName: String): String {
            val lower = deviceName.lowercase(Locale.ROOT)
            return when {
                "mali" in lower || "immortalis" in lower -> "ARM Mali"
                "adreno" in lower -> "Qualcomm Adreno"
                "powervr" in lower -> "Imagination PowerVR"
                "xclipse" in lower -> "Samsung Xclipse"
                "nvidia" in lower || "geforce" in lower -> "NVIDIA"
                "amd" in lower || "radeon" in lower -> "AMD"
                "intel" in lower -> "Intel"
                else -> "Unknown"
            }
        }

        fun parseVulkanDeviceInfos(output: String): List<VulkanDeviceInfo> {
            val result = ArrayList<VulkanDeviceInfo>()
            val matcher = VULKAN_DEVICE_PATTERN.matcher(output)
            while (matcher.find()) {
                val id = matcher.group(1)?.trim().orEmpty()
                val name = matcher.group(2)?.trim().orEmpty()
                val heap = matcher.group(3)?.toLongOrNull()
                if (id.isNotEmpty() && name.isNotEmpty() && !SOFTWARE_RENDERER_RE.matches(name)) {
                    result.add(VulkanDeviceInfo(id = id, name = name, vendor = inferVendor(name), heapMiB = heap))
                }
            }
            return result
        }

        fun parseVulkanDevices(output: String): List<Pair<String, String>> =
            parseVulkanDeviceInfos(output).map { it.id to it.name }

        fun classifyStartupLog(log: String): String? {
            val lower = log.lowercase(Locale.ROOT)
            return when {
                "unknown model architecture" in lower ||
                    "unsupported model architecture" in lower ||
                    "arch not supported" in lower -> "unsupported_architecture"
                "unsupported quantization" in lower ||
                    "unknown tensor type" in lower ||
                    "unsupported file_type" in lower ||
                    "unsupported ftype" in lower -> "unsupported_quantization"
                "missing tokenizer" in lower ||
                    "no tokenizer" in lower ||
                    "failed to load vocab" in lower -> "missing_tokenizer"
                "exceeds the available context" in lower ||
                    "n_ctx" in lower && "exceed" in lower -> "context_limit_exceeded"
                "out of memory" in lower ||
                    "bad_alloc" in lower ||
                    "allocation failed" in lower ||
                    "vk_error_out_of_device_memory" in lower ||
                    "vk_error_out_of_host_memory" in lower -> "out_of_memory"
                "not a gguf" in lower ||
                    "invalid gguf" in lower ||
                    "corrupted" in lower ||
                    "truncated" in lower ||
                    "bad magic" in lower -> "invalid_gguf"
                else -> null
            }
        }

        fun classifyHttpError(body: String): String {
            val lower = body.lowercase(Locale.ROOT)
            return when {
                "exceeds the available context" in lower ||
                    "context size" in lower ||
                    "prompt is too long" in lower -> "context_limit_exceeded"
                "out of memory" in lower -> "out_of_memory"
                else -> "invalid_response"
            }
        }

        private fun readVulkanApiVersion(context: Context): String? {
            val feat =
                context.packageManager.systemAvailableFeatures.firstOrNull {
                    it.name == "android.hardware.vulkan.version"
                } ?: return null
            val v = feat.version
            val major = (v shr 22) and 0x3ff
            val minor = (v shr 12) and 0x3ff
            val patch = v and 0xfff
            return "$major.$minor.$patch"
        }

        private fun readVulkanHardwareLevel(context: Context): Int? =
            context.packageManager.systemAvailableFeatures
                .firstOrNull { it.name == "android.hardware.vulkan.level" }
                ?.version
    }
}
