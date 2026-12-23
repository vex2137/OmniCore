package io.github.vex2137.omnicore

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// All durable chat/model data belongs to the backend. This is a transient API projection.
data class UiState(
    val localMode: Boolean = false,
    val connected: Boolean = false,
    val connecting: Boolean = false,
    val authorizationFailed: Boolean = false,
    val busy: Boolean = false,
    val error: String? = null,
    val url: String = "",
    val trustedLan: Boolean = false,
    val hasToken: Boolean = false,
    val theme: String = "system",
    val language: String = "en-US",
    val conversations: List<Conversation> = emptyList(),
    val models: List<ModelInfo> = emptyList(),
    val engines: List<EngineDiagnostic> = emptyList(),
    val selectedConversation: String? = null,
    val selectedModel: String? = null,
    val messages: List<Message> = emptyList(),
    val generation: Generation? = null,
    val draft: String = "",
    val parameters: Parameters = Parameters(),
    val repositories: List<HubRepository> = emptyList(),
    val remoteFiles: List<RemoteFile> = emptyList(),
    val downloads: List<Download> = emptyList(),
    val health: Health? = null,
    val diagnostics: Diagnostics = Diagnostics(),
    val reconnecting: Boolean = false,
    val loadedModelId: String? = null,
    val importProgress: Float? = null,
    val importingModelName: String? = null,
    val audioConfig: AudioExternalConfigDto? = null,
    val audioCapabilities: AudioCapabilitiesDto? = null,
    val audioJobs: List<AudioJobDto> = emptyList(),
    val audioBusy: Boolean = false,
    val audioNotice: String? = null,
) {
    val connectionStatus: ConnectionStatus
        get() =
            when {
                authorizationFailed -> ConnectionStatus.Unauthorized
                connecting || reconnecting -> ConnectionStatus.Connecting
                connected -> ConnectionStatus.Connected
                else -> ConnectionStatus.Disconnected
            }

    val generating: Boolean
        get() = generation?.terminal == false
}

class OmniViewModel(
    private val settings: ClientSettings,
    private val repository: (String, String) -> OmniRepository = ::OmniApi,
    private val io: kotlinx.coroutines.CoroutineDispatcher = Dispatchers.IO,
    private val localRepository: (() -> OmniRepository)? = null,
) : ViewModel() {
    private val mutable =
        MutableStateFlow(
            UiState(
                localMode = settings.localMode && localRepository != null,
                url = settings.url,
                trustedLan = settings.trustedLan,
                theme = settings.theme,
                language = settings.language,
                selectedConversation = settings.conversationId,
                parameters = settings.parameters,
            )
        )
    val state = mutable.asStateFlow()
    private var api: OmniRepository? = null
    private var events: Job? = null
    private var epoch = 0
    private var paused = false
    private var downloadUpdates: Job? = null
    private var recovery: Job? = null
    private var pending: GenerationRequest? = null
    private var pendingConversation: String? = null
    private var pendingImport: String? = null
    private var importProgressJob: Job? = null

    init {
        if (settings.localMode && localRepository != null) connectLocal()
        else if (settings.url.isNotBlank()) connect()
    }

    private fun error(exception: Exception) {
        if (exception is CancellationException) throw exception
        val code = (exception as? ApiFailure)?.code ?: "invalid_response"
        mutable.update {
            it.copy(
                error = code,
                authorizationFailed = it.authorizationFailed || code == "unauthorized",
                connected =
                    it.connected &&
                        code !in setOf("connection_error", "unauthorized", "forbidden_host", "forbidden_origin"),
            )
        }
    }

    fun dismissError() {
        mutable.update { it.copy(error = null) }
    }

    private fun action(block: suspend (OmniRepository) -> Unit) {
        val existing = api
        val localFactory = localRepository
        if (existing == null && !(mutable.value.localMode && localFactory != null)) {
            mutable.update { it.copy(error = "not_connected") }
            return
        }
        if (mutable.value.busy) return
        mutable.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                val service =
                    existing
                        ?: withContext(io) {
                            localFactory!!().also { created ->
                                api = created
                            }
                        }
                if (existing == null) {
                    val health = withContext(io) { service.health() }
                    mutable.update { it.copy(connected = true, health = health, reconnecting = false) }
                }
                block(service)
            } catch (e: Exception) {
                error(e)
            } finally {
                mutable.update { it.copy(busy = false) }
                if (!mutable.value.connected) scheduleReconnect()
            }
        }
    }

    private fun closeTransport() {
        epoch++
        events?.cancel()
        events = null
        downloadUpdates?.cancel()
        importProgressJob?.cancel()
        recovery?.cancel()
        api?.close()
        api = null
    }

    fun setLocalMode(enabled: Boolean) {
        if (mutable.value.busy || mutable.value.generating) return
        val canLocal = enabled && localRepository != null
        settings.localMode = canLocal
        mutable.update { it.copy(localMode = canLocal, error = null) }
        if (canLocal) {
            connectLocal()
        } else {
            closeTransport()
            mutable.update { it.copy(connected = false, conversations = emptyList(), models = emptyList(), messages = emptyList(), engines = emptyList(), generation = null) }
            if (settings.url.isNotBlank()) connect()
        }
    }

    fun connectLocal() {
        val factory = localRepository ?: return
        if (mutable.value.busy) return
        closeTransport()
        mutable.update {
            it.copy(
                localMode = true,
                busy = true,
                connecting = true,
                authorizationFailed = false,
                connected = false,
                error = null,
                reconnecting = false,
            )
        }
        viewModelScope.launch {
            var candidate: OmniRepository? = null
            try {
                val service = withContext(io) { factory() }
                candidate = service
                val health = withContext(io) { service.health() }
                api = service
                candidate = null
                observeLocalImportProgress(service)
                mutable.update { it.copy(connected = true, health = health, reconnecting = false) }
                refresh(service)
            } catch (e: Exception) {
                candidate?.close()
                closeTransport()
                mutable.update { it.copy(connected = false) }
                error(e)
            } finally {
                mutable.update { it.copy(busy = false, connecting = false) }
                val queuedImport = pendingImport
                if (queuedImport != null && mutable.value.connected) {
                    pendingImport = null
                    importModel(queuedImport)
                }
            }
        }
    }

    fun connect() {
        if (mutable.value.localMode && localRepository != null) {
            connectLocal()
            return
        }
        if (mutable.value.busy) return
        closeTransport()
        mutable.update {
            it.copy(
                busy = true,
                connecting = true,
                authorizationFailed = false,
                connected = false,
                error = null,
                reconnecting = false,
            )
        }
        viewModelScope.launch {
            var candidate: OmniRepository? = null
            try {
                val token = withContext(io) { settings.readToken() }
                val base = ConnectionPolicy.validatedUrl(settings.url, settings.trustedLan)
                val service = repository(base, token)
                candidate = service
                val health = service.health()
                api = service
                candidate = null
                mutable.update {
                    it.copy(
                        url = base,
                        hasToken = token.isNotEmpty(),
                        connected = true,
                        health = health,
                        reconnecting = false,
                    )
                }
                refresh(service)
                recoverGeneration(service)
                if (!paused) {
                    mutable.value.generation?.takeIf { !it.terminal }?.let { watch(service, it) }
                    pollDownloads(service)
                }
            } catch (e: Exception) {
                candidate?.close()
                closeTransport()
                mutable.update { it.copy(connected = false) }
                error(e)
            } finally {
                mutable.update { it.copy(busy = false) }
                mutable.update { it.copy(connecting = false) }
                if (!mutable.value.connected) scheduleReconnect()
            }
        }
    }

    private fun scheduleReconnect() {
        if (
            paused ||
                mutable.value.localMode ||
                settings.url.isBlank() ||
                mutable.value.authorizationFailed ||
                mutable.value.error in setOf("forbidden_host", "forbidden_origin") ||
                recovery?.isActive == true
        )
            return
        recovery =
            viewModelScope.launch {
                mutable.update { it.copy(reconnecting = true) }
                delay(3000)
                recovery = null
                if (!mutable.value.busy) connect() else scheduleReconnect()
            }
    }

    fun networkLost() {
        if (paused || settings.url.isBlank()) return
        epoch++
        events?.cancel()
        events = null
        mutable.update { it.copy(connected = false, reconnecting = !it.authorizationFailed) }
        if (!mutable.value.busy) scheduleReconnect()
    }

    fun networkAvailable() {
        if (
            !paused &&
                !mutable.value.authorizationFailed &&
                !mutable.value.connected &&
                !mutable.value.busy &&
                settings.url.isNotBlank()
        )
            connect()
    }

    fun saveConnection(raw: String, newToken: String, clearToken: Boolean, trustedLan: Boolean) {
        if ((mutable.value.generating && mutable.value.connected) || mutable.value.busy) return
        val trimmedToken = newToken.trim()
        mutable.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                val url = ConnectionPolicy.validatedUrl(raw, trustedLan)
                if (
                    settings.url.isNotBlank() &&
                        !ConnectionPolicy.sameOrigin(settings.url, url) &&
                        trimmedToken.isEmpty() &&
                        !clearToken
                )
                    throw ApiFailure("token_for_new_host")
                if (
                    trimmedToken.isNotEmpty() &&
                        (!trimmedToken.matches(Regex("[A-Za-z0-9]{32,}")) || trimmedToken.length > 4096)
                )
                    throw ApiFailure("invalid_token")
                withContext(io) {
                    if (trimmedToken.isNotEmpty() || clearToken) settings.storeToken(trimmedToken)
                    settings.url = url
                    settings.localMode = false
                    settings.trustedLan = trustedLan
                }
                if (url != mutable.value.url) {
                    settings.conversationId = null
                    settings.generationId = null
                    pending = null
                    pendingConversation = null
                    mutable.update {
                        UiState(
                            localMode = false,
                            url = url,
                            trustedLan = trustedLan,
                            theme = it.theme,
                            language = it.language,
                        )
                    }
                } else mutable.update { it.copy(localMode = false, url = url, trustedLan = trustedLan, busy = false) }
                connect()
            } catch (e: Exception) {
                mutable.update { it.copy(busy = false) }
                error(e)
            }
        }
    }

    fun setTheme(value: String) {
        if (value !in setOf("system", "light", "dark")) return
        settings.theme = value
        mutable.update { it.copy(theme = value) }
    }

    fun setLanguage(value: String) {
        if (value !in setOf("pl-PL", "en-US")) return
        settings.language = value
        mutable.update { it.copy(language = value) }
    }

    fun parameters(value: Parameters) {
        if (!value.valid()) {
            mutable.update { it.copy(error = "invalid_parameters") }
            return
        }
        if (mutable.value.generating || mutable.value.busy) return
        val id = mutable.value.selectedConversation
        if (id == null) {
            settings.parameters = value
            mutable.update { it.copy(parameters = value) }
        } else
            action { service ->
                service.saveParameters(id, value)
                settings.parameters = value
                mutable.update { it.copy(parameters = value) }
                refresh(service)
            }
    }

    fun draft(value: String) {
        if (value.length <= 60000) mutable.update { it.copy(draft = value) }
    }

    fun selectModel(id: String) {
        if (mutable.value.generating || mutable.value.busy) return
        val conversation = mutable.value.selectedConversation
        if (conversation == null) mutable.update { it.copy(selectedModel = id) }
        else
            action { service ->
                service.selectModel(conversation, id)
                val loadedId = (service as? LocalOmniRepository)?.loadedModelId()
                mutable.update { previous ->
                    previous.copy(
                        selectedModel = id,
                        loadedModelId = loadedId,
                        conversations =
                            previous.conversations.map {
                                if (it.id == conversation) it.copy(modelId = id) else it
                            },
                    )
                }
            }
    }

    fun refresh() {
        if (!mutable.value.connected) {
            connect()
            return
        }
        action {
            refresh(it)
            recoverGeneration(it)
        }
    }

    private suspend fun refresh(service: OmniRepository) {
        val conversations = service.conversations()
        val models = service.models()
        val engines = service.engines()
        val downloads = service.downloads()
        val diagnostics = service.diagnostics()
        val loadedId = (service as? LocalOmniRepository)?.loadedModelId()
        val audioCfg = if (mutable.value.localMode) null else runCatching { service.audioConfig() }.getOrNull()
        val audioCaps =
            if (mutable.value.localMode) null else runCatching { service.audioCapabilities() }.getOrNull()
        val audioJobs =
            if (mutable.value.localMode) emptyList() else runCatching { service.listAudioJobs() }.getOrDefault(emptyList())
        mutable.update { previous ->
            previous.copy(
                conversations = conversations,
                models = models,
                engines = engines,
                downloads = downloads,
                diagnostics = diagnostics,
                loadedModelId = loadedId,
                audioConfig = audioCfg,
                audioCapabilities = audioCaps,
                audioJobs = audioJobs,
                selectedModel =
                    previous.selectedModel?.takeIf { id -> models.any { it.id == id } }
                        ?: models.firstOrNull()?.id,
            )
        }
        mutable.value.selectedConversation?.let { id ->
            if (conversations.any { it.id == id }) {
                val conversation = conversations.first { it.id == id }
                mutable.update {
                    it.copy(
                        selectedModel = conversation.modelId ?: it.selectedModel,
                        parameters = conversation.parameters,
                    )
                }
                loadMessages(service, id)
            } else {
                settings.conversationId = null
                settings.generationId = null
                mutable.update {
                    it.copy(
                        selectedConversation = null,
                        messages = emptyList(),
                        generation = null,
                        draft = "",
                    )
                }
            }
        }
        mutable.value.generation?.takeIf { !it.terminal }?.let { accept(service.generation(it.id)) }
    }

    fun createConversation(title: String) = action { service ->
        val conversation =
            service.create(title.take(256), mutable.value.selectedModel, settings.parameters)
        settings.conversationId = conversation.id
        settings.generationId = null
        mutable.update {
            it.copy(
                conversations = listOf(conversation) + it.conversations,
                selectedConversation = conversation.id,
                messages = emptyList(),
                generation = null,
                draft = "",
                parameters = conversation.parameters,
            )
        }
    }

    fun openConversation(id: String) {
        if (mutable.value.generating || mutable.value.busy) return
        settings.conversationId = id
        settings.generationId = null
        mutable.update { previous ->
            previous.copy(
                selectedConversation = id,
                parameters =
                    previous.conversations.find { it.id == id }?.parameters ?: previous.parameters,
                messages = emptyList(),
                generation = null,
                selectedModel =
                    previous.conversations.find { it.id == id }?.modelId ?: previous.selectedModel,
                draft = "",
            )
        }
        action {
            loadMessages(it, id)
            recoverGeneration(it)
        }
    }

    private suspend fun loadMessages(service: OmniRepository, id: String) {
        val messages = service.messages(id)
        mutable.update { if (it.selectedConversation == id) it.copy(messages = messages) else it }
    }

    fun rename(id: String, title: String) = action { service ->
        service.rename(id, title.take(256))
        refresh(service)
    }

    fun delete(id: String) = action { service ->
        service.delete(id)
        refresh(service)
    }

    fun retryMessage() {
        val current = mutable.value
        if (!current.connected || current.busy || current.generating) return
        if (current.draft.isBlank()) {
            val previous = current.messages.lastOrNull { it.role == "user" } ?: return
            draft(previous.content)
        }
        send()
    }

    fun send() {
        val state = mutable.value
        if (state.generating || state.busy || state.draft.isBlank()) return
        val conversation =
            state.selectedConversation
                ?: run {
                    mutable.update { it.copy(error = "conversation_required") }
                    return
                }
        val model =
            state.selectedModel
                ?: run {
                    mutable.update { it.copy(error = "model_required") }
                    return
                }
        val request =
            pending?.takeIf {
                pendingConversation == conversation &&
                    it.content == state.draft &&
                    it.modelId == model
            } ?: GenerationRequest(state.draft, UUID.randomUUID().toString(), model)
        pending = request
        pendingConversation = conversation
        action { service ->
            val currentConv = mutable.value.conversations.firstOrNull { it.id == conversation }
            val derivedTitle =
                if (currentConv != null && isDefaultConversationTitle(currentConv.title)) {
                    deriveConversationTitle(request.content)
                } else {
                    ""
                }
            val record = service.generate(conversation, request)
            pending = null
            pendingConversation = null
            if (derivedTitle.isNotBlank()) {
                runCatching { service.rename(conversation, derivedTitle) }
                mutable.update { prev ->
                    prev.copy(
                        conversations =
                            prev.conversations.map {
                                if (it.id == conversation)
                                    it.copy(
                                        title = derivedTitle,
                                        lastMessagePreview = deriveConversationTitle(request.content, 64),
                                    )
                                else it
                            }
                    )
                }
            }
            mutable.update { it.copy(draft = "", generation = record) }
            loadMessages(service, conversation)
            settings.generationId = record.id
            if (!paused) watch(service, record)
        }
    }

    private suspend fun recoverGeneration(service: OmniRepository) {
        val id =
            settings.generationId
                ?: mutable.value.messages.lastOrNull { it.generationId != null }?.generationId
                ?: return
        try {
            val record = service.generation(id)
            if (record.conversationId != mutable.value.selectedConversation) return
            val previous = mutable.value.generation
            if (previous?.id == record.id && !acceptSnapshot(previous, record)) return
            mutable.update { it.copy(generation = record) }
            settings.generationId = if (record.terminal) null else record.id
        } catch (e: ApiFailure) {
            if (e.code == "not_found") settings.generationId = null else throw e
        }
    }

    private fun watch(service: OmniRepository, record: Generation) {
        epoch++
        val current = epoch
        events?.cancel()
        if (paused || record.terminal) return
        events =
            viewModelScope.launch {
                var backoff = 500L
                while (
                    isActive &&
                        !paused &&
                        epoch == current &&
                        mutable.value.generation?.terminal == false
                ) {
                    try {
                        service.snapshots(record.id).collect { snapshot ->
                            if (epoch == current && snapshot.id == record.id) {
                                accept(snapshot, markConnected = true)
                            }
                        }
                    } catch (e: Exception) {
                        if (e is CancellationException) throw e
                        if ((e as? ApiFailure)?.code in setOf("unauthorized", "forbidden_host", "forbidden_origin")) {
                            error(e)
                            return@launch
                        }
                    }
                    if (epoch != current || mutable.value.generation?.terminal != false) break
                    mutable.update { it.copy(reconnecting = true) }
                    delay(backoff)
                    backoff = (backoff * 2).coerceAtMost(8000)
                    try {
                        val next = service.generation(record.id)
                        if (epoch == current) accept(next)
                    } catch (e: Exception) {
                        error(e)
                        if ((e as? ApiFailure)?.code == "unauthorized") return@launch
                    }
                }
            }
    }

    private fun accept(record: Generation, markConnected: Boolean = false) {
        val previous = mutable.value.generation
        val accepted = previous?.id == record.id && acceptSnapshot(previous, record)
        if (!accepted) {
            if (markConnected) {
                mutable.update {
                    if (it.connected && !it.reconnecting && it.error == null) it
                    else it.copy(connected = true, reconnecting = false, error = null)
                }
            }
            return
        }
        mutable.update {
            if (markConnected) {
                it.copy(
                    connected = true,
                    reconnecting = false,
                    error = null,
                    generation = record,
                )
            } else {
                it.copy(generation = record)
            }
        }
        settings.generationId = if (record.terminal) null else record.id
        if (record.terminal) {
            epoch++
            events?.cancel()
            events = null
            if (record.errorCode != null) mutable.update { it.copy(error = record.errorCode) }
            api?.let { service ->
                viewModelScope.launch {
                    try {
                        loadMessages(service, record.conversationId)
                        if (mutable.value.localMode) {
                            val models = service.models()
                            val engines = service.engines()
                            val diagnostics = service.diagnostics()
                            val loadedId = (service as? LocalOmniRepository)?.loadedModelId()
                            mutable.update {
                                it.copy(
                                    models = models,
                                    engines = engines,
                                    diagnostics = diagnostics,
                                    loadedModelId = loadedId,
                                )
                            }
                        }
                    } catch (e: Exception) {
                        error(e)
                    }
                }
            }
        }
    }

    fun cancel() {
        val record = mutable.value.generation?.takeIf { !it.terminal } ?: return
        val service = api ?: return
        viewModelScope.launch {
            try {
                accept(service.cancel(record.id))
            } catch (e: Exception) {
                error(e)
            }
        }
    }

    fun pause() {
        paused = true
        recovery?.cancel()
        downloadUpdates?.cancel()
        epoch++
        events?.cancel()
        events = null
        if (mutable.value.localMode && mutable.value.generating) {
            val activeId = mutable.value.generation?.id
            val service = api
            if (activeId != null && service != null) {
                viewModelScope.launch(io) { runCatching { service.cancel(activeId) } }
            }
        }
    }

    fun resume() {
        val wasPaused = paused
        paused = false
        if (wasPaused) {
            if (mutable.value.localMode && localRepository != null) {
                if (api == null) connectLocal()
            } else if (settings.url.isNotBlank()) {
                connect()
            }
        }
    }

    private fun pollDownloads(service: OmniRepository) {
        downloadUpdates?.cancel()
        downloadUpdates =
            viewModelScope.launch {
                while (isActive && !paused) {
                    delay(2000)
                    try {
                        val records = service.downloads()
                        mutable.update { it.copy(downloads = records) }
                    } catch (e: Exception) {
                        if (e is CancellationException) throw e
                        error(e)
                        scheduleReconnect()
                        return@launch
                    }
                }
            }
    }

    fun searchHub(query: String) = action { service ->
        if (query.isBlank() || query.length > 256) throw ApiFailure("invalid_model_source")
        val records = service.search(query.trim())
        mutable.update { it.copy(repositories = records, remoteFiles = emptyList()) }
    }

    fun hubFiles(repository: String) = action { service ->
        val files = service.files(repository.trim())
        mutable.update { it.copy(remoteFiles = files) }
    }

    fun download(file: RemoteFile) = action { service ->
        service.download(file)
        val records = service.downloads()
        mutable.update { it.copy(downloads = records) }
    }

    fun cancelDownload(id: String) = action { service ->
        service.cancelDownload(id)
        val records = service.downloads()
        mutable.update { it.copy(downloads = records) }
    }

    fun resumeDownload(id: String) = action { service ->
        service.resumeDownload(id)
        val records = service.downloads()
        mutable.update { it.copy(downloads = records) }
    }

    fun loadModel(id: String) = action { service ->
        val current = mutable.value
        val ollama = current.models.firstOrNull { it.id == id }?.backend == "ollama"
        service.load(
            id,
            if (ollama) current.parameters.copy(device = "cpu", gpuLayers = 0, gpuOffloadMode = "cpu")
            else current.parameters,
        )
        refresh(service)
    }

    fun unloadModel(id: String) = action { service ->
        service.unload(id)
        refresh(service)
    }

    fun removeModel(id: String) = action { service ->
        service.removeModel(id)
        refresh(service)
    }

    fun importModel(path: String) {
        if (mutable.value.busy && mutable.value.localMode) {
            pendingImport = path
            return
        }
        action { service ->
            service.importModel(path)
            refresh(service)
        }
    }

    fun dismissAudioNotice() {
        mutable.update { it.copy(audioNotice = null) }
    }

    fun refreshAudioStudio() {
        val service = api ?: return
        if (mutable.value.localMode || mutable.value.audioBusy) return
        mutable.update { it.copy(audioBusy = true, error = null) }
        viewModelScope.launch {
            try {
                val cfg = withContext(io) { runCatching { service.audioConfig() }.getOrNull() }
                val caps = withContext(io) { runCatching { service.audioCapabilities() }.getOrNull() }
                val jobs =
                    withContext(io) { runCatching { service.listAudioJobs() }.getOrDefault(emptyList()) }
                mutable.update {
                    it.copy(audioConfig = cfg, audioCapabilities = caps, audioJobs = jobs)
                }
            } catch (e: Exception) {
                error(e)
            } finally {
                mutable.update { it.copy(audioBusy = false) }
            }
        }
    }

    fun saveAudioExternalConfig(
        rawUrl: String,
        apiStyle: String,
        allowPrivateNetwork: Boolean,
        resetToEnv: Boolean = false,
    ) {
        val service = api ?: run {
            mutable.update { it.copy(error = "not_connected") }
            return
        }
        if (mutable.value.localMode || mutable.value.audioBusy) return
        mutable.update { it.copy(audioBusy = true, error = null, audioNotice = null) }
        viewModelScope.launch {
            try {
                val payload =
                    if (resetToEnv) AudioExternalConfigUpdateDto(resetToEnv = true)
                    else
                        AudioExternalConfigUpdateDto(
                            externalUrl = rawUrl.trim().ifBlank { null },
                            apiStyle = apiStyle,
                            allowPrivateNetwork = allowPrivateNetwork,
                        )
                val saved = withContext(io) { service.saveAudioConfig(payload) }
                val caps = withContext(io) { runCatching { service.audioCapabilities() }.getOrNull() }
                mutable.update {
                    it.copy(
                        audioConfig = saved,
                        audioCapabilities = caps ?: it.audioCapabilities,
                        audioNotice =
                            if (saved.status?.available == true) "ready"
                            else saved.status?.errorDetail ?: "saved",
                    )
                }
            } catch (e: Exception) {
                error(e)
            } finally {
                mutable.update { it.copy(audioBusy = false) }
            }
        }
    }

    fun submitAudioGeneration(mode: String, prompt: String, durationSeconds: Double) {
        val service = api ?: run {
            mutable.update { it.copy(error = "not_connected") }
            return
        }
        val clean = prompt.trim()
        if (mutable.value.localMode || mutable.value.audioBusy || clean.isEmpty()) return
        mutable.update { it.copy(audioBusy = true, error = null, audioNotice = null) }
        viewModelScope.launch {
            try {
                val defaultDuration =
                    if (mode == "music") durationSeconds.coerceIn(2.0, 300.0)
                    else durationSeconds.coerceIn(0.5, 120.0)
                val job =
                    withContext(io) {
                        service.submitAudioJob(
                            AudioGenerationRequestDto(
                                mode = mode,
                                prompt = clean,
                                durationSeconds = defaultDuration,
                                outputFormat = "wav",
                            )
                        )
                    }
                val jobs =
                    withContext(io) {
                        runCatching { service.listAudioJobs() }.getOrDefault(listOf(job))
                    }
                mutable.update {
                    it.copy(
                        audioJobs =
                            if (jobs.any { j -> j.id == job.id }) jobs else listOf(job) + jobs,
                        audioNotice = "queued",
                    )
                }
            } catch (e: Exception) {
                error(e)
            } finally {
                mutable.update { it.copy(audioBusy = false) }
            }
        }
    }

    private fun observeLocalImportProgress(service: OmniRepository) {
        importProgressJob?.cancel()
        val local = service as? LocalOmniRepository ?: return
        importProgressJob =
            viewModelScope.launch {
                local.importProgress.collect { pair ->
                    mutable.update {
                        it.copy(importProgress = pair?.first, importingModelName = pair?.second)
                    }
                }
            }
    }

    /** Export redacted diagnostic metadata (never includes prompts, responses, or file paths). */
    fun diagnosticReportText(): String {
        val s = mutable.value
        return buildString {
            appendLine("OmniCore ${BuildConfig.VERSION_NAME} Diagnostics")
            appendLine("Mode: ${if (s.localMode) "on-device" else "remote"}")
            appendLine("Status: ${s.connectionStatus}")
            s.engines.forEach { diag ->
                appendLine(
                    "Engine: ${diag.info.id} (${diag.info.version ?: "unknown"}), " +
                        "available=${diag.info.available}, caps=${diag.info.capabilities.joinToString()}"
                )
                diag.vulkan?.let { vk ->
                    appendLine(
                        "Vulkan: supported=${vk.supported}, api=${vk.apiVersion ?: "n/a"}, " +
                            "level=${vk.hardwareLevel ?: "n/a"}, device=${vk.deviceName ?: "none"}, " +
                            "vendor=${vk.vendor ?: "n/a"}, heapMiB=${vk.reportedHeapMiB ?: "n/a"}, " +
                            "unifiedMemory=${vk.unifiedMemory}, activeLayers=${vk.activeLayers}, " +
                            "fallback=${vk.fallbackReason ?: "none"}"
                    )
                    vk.diagnosticSummary?.let { appendLine("VulkanStartup: $it") }
                }
            }
            val model = s.models.firstOrNull { it.id == (s.loadedModelId ?: s.selectedModel) }
            model?.let {
                appendLine(
                    "ActiveModel: ${it.name} arch=${it.architecture ?: "unknown"} " +
                        "quant=${it.quantization ?: "unknown"} ctx=${it.contextLength ?: "n/a"} compat=${it.compatibility}"
                )
            }
            s.generation?.let { g ->
                appendLine(
                    "LastGeneration: state=${g.state}, err=${g.errorCode ?: "none"}, " +
                        "device=${g.executionDevice ?: "n/a"}, layers=${g.gpuOffloadedLayers ?: 0}, " +
                        "tok/s=${g.tokensPerSecond ?: "n/a"}, ttft=${g.ttftSeconds ?: "n/a"}"
                )
            }
        }
    }

    override fun onCleared() {
        epoch++
        events?.cancel()
        downloadUpdates?.cancel()
        importProgressJob?.cancel()
        recovery?.cancel()
        api?.close()
    }
}
