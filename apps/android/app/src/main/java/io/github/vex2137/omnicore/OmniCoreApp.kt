@file:OptIn(
    androidx.compose.material3.ExperimentalMaterial3Api::class,
    androidx.compose.foundation.layout.ExperimentalLayoutApi::class,
)

package io.github.vex2137.omnicore

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.Crossfade
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.vex2137.omnicore.ui.components.MarkdownContent
import io.github.vex2137.omnicore.ui.theme.BadgeChip
import io.github.vex2137.omnicore.ui.theme.LocalOmniPalette
import io.github.vex2137.omnicore.ui.theme.OmniCard
import io.github.vex2137.omnicore.ui.theme.OmniSectionHeader
import io.github.vex2137.omnicore.ui.theme.OmniTheme
import io.github.vex2137.omnicore.ui.theme.StatusPill
import io.github.vex2137.omnicore.ui.theme.tabular
import java.time.Duration
import java.time.Instant
import kotlinx.coroutines.delay

@Composable
fun OmniCoreApp(vm: OmniViewModel, onLanguage: (String) -> Unit) {
    val state by vm.state.collectAsStateWithLifecycle()
    val dark = state.theme == "dark" || (state.theme == "system" && isSystemInDarkTheme())
    OmniTheme(darkTheme = dark) {
        val palette = LocalOmniPalette.current
        var page by rememberSaveable { mutableIntStateOf(0) }
        BackHandler(enabled = page != 0) { page = 0 }

        val labels =
            listOf(
                R.string.home,
                R.string.chat,
                R.string.models,
                R.string.settings,
                R.string.diagnostics,
            )
        val navigationLabels =
            listOf(
                R.string.nav_home,
                R.string.nav_chat,
                R.string.nav_models,
                R.string.nav_settings,
                R.string.nav_diagnostics,
            )
        val statusLabel =
            when {
                state.localMode && state.connected ->
                    if (state.engines.firstOrNull()?.info?.available == false)
                        R.string.local_engine_unavailable
                    else R.string.local_ready
                state.connectionStatus == ConnectionStatus.Connected -> R.string.connected
                state.connectionStatus == ConnectionStatus.Connecting -> R.string.connecting
                state.connectionStatus == ConnectionStatus.Disconnected -> R.string.disconnected
                else -> R.string.auth_failed
            }
        val (statusDot, statusBg) =
            when {
                state.localMode && state.connected && state.engines.firstOrNull()?.info?.available != false ->
                    palette.success to palette.successSoft
                state.connectionStatus == ConnectionStatus.Connected ->
                    palette.success to palette.successSoft
                state.connectionStatus == ConnectionStatus.Connecting ->
                    palette.warning to palette.warningSoft
                state.connectionStatus == ConnectionStatus.Unauthorized ->
                    palette.danger to palette.dangerSoft
                else -> palette.textMuted to palette.surfaceElevated
            }
        val icons =
            listOf(
                Icons.Default.Home,
                Icons.AutoMirrored.Filled.Chat,
                Icons.Default.Memory,
                Icons.Default.Tune,
                Icons.Default.MonitorHeart,
            )

        val activeModelName =
            state.models.firstOrNull { it.id == state.selectedModel }?.name
        val subtitle =
            when (page) {
                1 -> activeModelName ?: stringResource(R.string.chat)
                else ->
                    if (state.localMode) stringResource(R.string.mode_on_device)
                    else state.url.removePrefix("https://").removePrefix("http://").ifBlank { null }
            }

        BoxWithConstraints(Modifier.fillMaxSize().background(palette.canvas)) {
            val wide = maxWidth >= 800.dp
            Row(Modifier.fillMaxSize()) {
                if (wide) {
                    NavigationRail(
                        containerColor = palette.surface,
                        contentColor = palette.textPrimary,
                    ) {
                        labels.forEachIndexed { i, label ->
                            NavigationRailItem(
                                selected = page == i,
                                onClick = { page = i },
                                icon = { Icon(icons[i], stringResource(label)) },
                                label = { Text(stringResource(label), maxLines = 1) },
                                colors =
                                    NavigationRailItemDefaults.colors(
                                        selectedIconColor = palette.accent,
                                        selectedTextColor = palette.accent,
                                        indicatorColor = palette.accentSoft,
                                        unselectedIconColor = palette.textMuted,
                                        unselectedTextColor = palette.textMuted,
                                    ),
                            )
                        }
                    }
                    VerticalDivider(color = palette.border)
                }
                Scaffold(
                    modifier = Modifier.weight(1f).testTag("app"),
                    containerColor = palette.canvas,
                    topBar = {
                        Column {
                            TopAppBar(
                                colors =
                                    TopAppBarDefaults.topAppBarColors(
                                        containerColor = palette.surface,
                                        titleContentColor = palette.textPrimary,
                                    ),
                                title = {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                                    ) {
                                        Surface(
                                            shape = RoundedCornerShape(10.dp),
                                            color = palette.surfaceElevated,
                                            border = BorderStroke(1.dp, palette.border),
                                            modifier = Modifier.size(36.dp),
                                        ) {
                                            Box(contentAlignment = Alignment.Center) {
                                                Icon(
                                                    painterResource(R.drawable.ic_omnicore),
                                                    null,
                                                    Modifier.size(24.dp),
                                                    tint = Color.Unspecified,
                                                )
                                            }
                                        }
                                        Column {
                                            Text(
                                                "OmniCore",
                                                style = MaterialTheme.typography.titleMedium,
                                                color = palette.textPrimary,
                                                maxLines = 1,
                                            )
                                            if (!subtitle.isNullOrBlank()) {
                                                Text(
                                                    subtitle,
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = palette.textMuted,
                                                    maxLines = 1,
                                                    overflow = TextOverflow.Ellipsis,
                                                )
                                            }
                                        }
                                    }
                                },
                                actions = {
                                    StatusPill(
                                        label = stringResource(statusLabel),
                                        dotColor = statusDot,
                                        backgroundColor = statusBg,
                                        onClick = {
                                            if (state.connected) vm.refresh()
                                            else if (state.url.isNotBlank()) vm.connect()
                                            else page = 3
                                        },
                                        enabled = !state.busy,
                                        modifier = Modifier.padding(end = 12.dp),
                                    )
                                },
                            )
                            HorizontalDivider(color = palette.border)
                        }
                    },
                    bottomBar = {
                        if (!wide) {
                            Column {
                                HorizontalDivider(color = palette.border)
                                NavigationBar(
                                    containerColor = palette.surface,
                                    tonalElevation = 0.dp,
                                ) {
                                    labels.forEachIndexed { i, label ->
                                        NavigationBarItem(
                                            selected = page == i,
                                            onClick = { page = i },
                                            icon = {
                                                Icon(
                                                    icons[i],
                                                    stringResource(label),
                                                    modifier = Modifier.size(22.dp),
                                                )
                                            },
                                            label = {
                                                Text(
                                                    stringResource(navigationLabels[i]),
                                                    style = MaterialTheme.typography.labelSmall,
                                                    maxLines = 1,
                                                    overflow = TextOverflow.Ellipsis,
                                                )
                                            },
                                            colors =
                                                NavigationBarItemDefaults.colors(
                                                    selectedIconColor = palette.accent,
                                                    selectedTextColor = palette.accent,
                                                    indicatorColor = palette.accentSoft,
                                                    unselectedIconColor = palette.textMuted,
                                                    unselectedTextColor = palette.textMuted,
                                                ),
                                            modifier = Modifier.testTag("nav_$i"),
                                        )
                                    }
                                }
                            }
                        }
                    },
                ) { padding ->
                    Column(
                        Modifier.padding(padding).consumeWindowInsets(padding).fillMaxSize()
                    ) {
                        if (state.busy) {
                            LinearProgressIndicator(
                                modifier = Modifier.fillMaxWidth().height(2.dp).testTag("busy"),
                                color = palette.accent,
                                trackColor = palette.border,
                            )
                        }
                        AnimatedVisibility(visible = state.error != null) {
                            state.error?.let { ErrorBanner(it, vm::dismissError) }
                        }
                        AnimatedVisibility(visible = state.reconnecting) {
                            Surface(
                                color = palette.warningSoft,
                                border = BorderStroke(1.dp, palette.warning.copy(alpha = 0.35f)),
                                shape = RoundedCornerShape(12.dp),
                                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                            ) {
                                Row(
                                    Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                ) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(14.dp),
                                        strokeWidth = 2.dp,
                                        color = palette.warning,
                                    )
                                    Text(
                                        stringResource(R.string.reconnecting),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = palette.textPrimary,
                                    )
                                }
                            }
                        }
                        Box(Modifier.weight(1f).fillMaxWidth()) {
                            Crossfade(targetState = page, label = "navigation") { selectedPage ->
                                when (selectedPage) {
                                    0 -> HomeScreen(state, vm) { page = it }
                                    1 -> ChatScreen(state, vm)
                                    2 -> ModelsScreen(state, vm)
                                    3 -> SettingsScreen(state, vm, onLanguage)
                                    4 -> DiagnosticsScreen(state, vm)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun errorMessageRes(code: String): Int =
    when (code) {
        "connection_error",
        "not_connected" -> R.string.error_connection
        "token_for_new_host" -> R.string.error_new_host
        "unauthorized" -> R.string.error_auth
        "forbidden_host" -> R.string.error_forbidden_host
        "forbidden_origin" -> R.string.error_forbidden_origin
        "invalid_url" -> R.string.error_url
        "https_required" -> R.string.error_https
        "invalid_token" -> R.string.error_token
        "token_unavailable" -> R.string.error_keystore
        "invalid_parameters" -> R.string.error_parameters
        "model_required" -> R.string.error_model
        "conversation_required" -> R.string.error_conversation
        "empty_response" -> R.string.error_empty_response
        "reasoning_limit_reached" -> R.string.error_reasoning_limit
        "context_limit_exceeded" -> R.string.error_context_limit
        "gpu_unavailable",
        "gpu_offload_unverified",
        "cuda_runtime_unavailable",
        "gpu_layers_required" -> R.string.error_gpu
        "out_of_memory" -> R.string.error_memory
        "engine_unavailable" -> R.string.error_engine
        "unsupported_architecture" -> R.string.error_unsupported_architecture
        "unsupported_quantization" -> R.string.error_unsupported_quantization
        "missing_tokenizer" -> R.string.error_missing_tokenizer
        "incomplete_gguf" -> R.string.error_incomplete_gguf
        "unsupported_gguf_version" -> R.string.error_unsupported_gguf_version
        "multipart_gguf_unsupported" -> R.string.error_multipart_gguf
        "invalid_gguf" -> R.string.error_invalid_gguf
        "insufficient_storage" -> R.string.error_insufficient_storage
        "model_import_failed" -> R.string.error_model_import
        "model_not_found" -> R.string.error_model_not_found
        "model_permission_denied" -> R.string.error_model_permission
        "model_load_failed",
        "model_load_timeout" -> R.string.error_model_load
        "stream_disconnected" -> R.string.error_stream
        "audio_invalid_endpoint" -> R.string.error_audio_invalid_endpoint
        "audio_mode_unsupported", "audio_engine_unavailable" -> R.string.error_audio_unavailable
        else -> R.string.error_generic
    }

@Composable
private fun ErrorBanner(code: String, dismiss: () -> Unit) {
    val palette = LocalOmniPalette.current
    val text = errorMessageRes(code)
    Surface(
        color = palette.dangerSoft,
        border = BorderStroke(1.dp, palette.danger.copy(alpha = 0.45f)),
        shape = RoundedCornerShape(14.dp),
        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
    ) {
        Row(
            Modifier.padding(start = 12.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(
                Icons.Default.ErrorOutline,
                contentDescription = null,
                tint = palette.danger,
                modifier = Modifier.size(20.dp),
            )
            Text(
                stringResource(text, code),
                style = MaterialTheme.typography.bodySmall,
                color = palette.textPrimary,
                modifier = Modifier.weight(1f).testTag("error"),
            )
            IconButton(onClick = dismiss) {
                Icon(
                    Icons.Default.Close,
                    stringResource(R.string.dismiss),
                    tint = palette.textSecondary,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    }
}

@Composable
private fun HomeScreen(s: UiState, vm: OmniViewModel, navigate: (Int) -> Unit) {
    val palette = LocalOmniPalette.current
    val title = stringResource(R.string.new_chat)
    val activeEngine = s.engines.firstOrNull { it.info.available } ?: s.engines.firstOrNull()
    var showAudioSheet by remember { mutableStateOf(false) }
    var activeStudioSheet by remember { mutableStateOf<String?>(null) }

    val engineDisplayValue = activeEngine?.info?.id?.let(::formatEngineBadge) ?: "—"
    val engineSubPrefix = activeEngine?.info?.id?.let(::formatEngineSubtitle).orEmpty()
    val engineAvailText =
        stringResource(
            if (activeEngine?.info?.available == true) R.string.available else R.string.unavailable
        )
    val engineCaption =
        if (engineSubPrefix.isNotEmpty()) "$engineSubPrefix · $engineAvailText" else engineAvailText

    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        contentPadding = PaddingValues(vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    stringResource(R.string.headline),
                    style = MaterialTheme.typography.headlineMedium,
                    color = palette.textPrimary,
                )
                Text(
                    stringResource(R.string.home_hint),
                    style = MaterialTheme.typography.bodyMedium,
                    color = palette.textSecondary,
                )
            }
        }

        if (!s.localMode && s.url.isBlank()) {
            item {
                OmniCard(
                    modifier = Modifier.testTag("first_run"),
                    borderColor = palette.accent.copy(alpha = 0.45f),
                ) {
                    OmniSectionHeader(
                        title = stringResource(R.string.setup_title),
                        icon = Icons.Default.Lan,
                    )
                    Text(
                        stringResource(R.string.setup_steps),
                        style = MaterialTheme.typography.bodySmall,
                        color = palette.textSecondary,
                    )
                    Button(
                        onClick = { navigate(3) },
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.height(44.dp),
                    ) {
                        Text(stringResource(R.string.configure))
                    }
                }
            }
        }

        // Hero mode card (status pill lives in top bar to avoid duplication)
        item {
            OmniCard(borderColor = palette.borderStrong) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = palette.accentSoft,
                        border = BorderStroke(1.dp, palette.accent.copy(alpha = 0.3f)),
                        modifier = Modifier.size(40.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(
                                if (s.localMode) Icons.Default.PhoneAndroid else Icons.Default.Dns,
                                contentDescription = null,
                                tint = palette.accent,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            text =
                                stringResource(
                                    if (s.localMode) R.string.mode_on_device
                                    else R.string.mode_remote
                                ),
                            style = MaterialTheme.typography.titleMedium,
                            color = palette.textPrimary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            text =
                                if (s.localMode) stringResource(R.string.mode_on_device_sub)
                                else s.url.ifBlank { stringResource(R.string.url_example) },
                            style = MaterialTheme.typography.bodySmall,
                            color = palette.textSecondary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    OutlinedIconButton(
                        onClick = { navigate(3) },
                        border = BorderStroke(1.dp, palette.borderStrong),
                        modifier = Modifier.size(38.dp),
                    ) {
                        Icon(
                            Icons.Default.SwapHoriz,
                            contentDescription = stringResource(R.string.execution_mode),
                            tint = palette.textSecondary,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
                Button(
                    onClick = { navigate(if (s.connected) 1 else 3) },
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) {
                    Icon(
                        if (s.connected) Icons.AutoMirrored.Filled.Chat else Icons.Default.Tune,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        stringResource(if (s.connected) R.string.open_chat else R.string.configure)
                    )
                }
            }
        }

        // 2x2 Metric Grid
        item {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    DashboardMetricCard(
                        icon = Icons.Default.Memory,
                        label = stringResource(R.string.metric_models),
                        value = s.models.size.toString(),
                        caption = stringResource(R.string.models_count, s.models.size),
                        accent = palette.accent,
                        onClick = { navigate(2) },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                    DashboardMetricCard(
                        icon = Icons.Default.DeveloperBoard,
                        label = stringResource(R.string.metric_engine),
                        value = engineDisplayValue,
                        caption = engineCaption,
                        accent =
                            if (activeEngine?.info?.available == true) palette.success
                            else palette.textMuted,
                        onClick = { navigate(4) },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    DashboardMetricCard(
                        icon = Icons.Default.Forum,
                        label = stringResource(R.string.metric_chats),
                        value = s.conversations.size.toString(),
                        caption = stringResource(R.string.recent),
                        accent = palette.accentIndigo,
                        onClick = { navigate(1) },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                    DashboardMetricCard(
                        icon = if (s.localMode) Icons.Default.PhoneAndroid else Icons.Default.Dns,
                        label = stringResource(R.string.metric_mode),
                        value = if (s.localMode) "Offline" else "LAN",
                        caption =
                            activeEngine?.gpuDevices?.firstOrNull()?.substringAfter(": ")
                                ?: activeEngine?.vulkan?.deviceName
                                ?: stringResource(if (s.localMode) R.string.mode_cpu else R.string.mode_remote),
                        accent = palette.success,
                        onClick = { navigate(3) },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                }
            }
        }

        // Multi-Studio Quick Access (Audio, Images, Video, Agents)
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OmniSectionHeader(
                    title = stringResource(R.string.studios_section),
                    icon = Icons.Default.AutoAwesome,
                    modifier = Modifier.padding(top = 2.dp),
                )
                Row(
                    modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    StudioQuickCard(
                        icon = Icons.Default.GraphicEq,
                        title = stringResource(R.string.studio_audio),
                        subtitle = stringResource(R.string.studio_audio_sub),
                        accent = palette.accentIndigo,
                        online = !s.localMode && s.connected,
                        onClick = {
                            if (!s.localMode && s.connected) vm.refreshAudioStudio()
                            showAudioSheet = true
                        },
                        modifier = Modifier.weight(1f).fillMaxHeight().testTag("studio_audio_card"),
                    )
                    StudioQuickCard(
                        icon = Icons.Default.Image,
                        title = stringResource(R.string.studio_images),
                        subtitle = stringResource(R.string.studio_images_sub),
                        accent = palette.accent,
                        online = !s.localMode && s.connected,
                        onClick = { activeStudioSheet = "images" },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                }
                Row(
                    modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    StudioQuickCard(
                        icon = Icons.Default.Videocam,
                        title = stringResource(R.string.studio_video),
                        subtitle = stringResource(R.string.studio_video_sub),
                        accent = palette.warning,
                        online = !s.localMode && s.connected,
                        onClick = { activeStudioSheet = "videos" },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                    StudioQuickCard(
                        icon = Icons.Default.SmartToy,
                        title = stringResource(R.string.studio_agents),
                        subtitle = stringResource(R.string.studio_agents_sub),
                        accent = palette.success,
                        online = !s.localMode && s.connected,
                        onClick = { activeStudioSheet = "agents" },
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                    )
                }
            }
        }

        if (s.connected && s.models.isEmpty()) {
            item {
                OmniCard {
                    Text(
                        stringResource(R.string.no_models),
                        style = MaterialTheme.typography.bodySmall,
                        color = palette.textSecondary,
                    )
                    OutlinedButton(
                        onClick = { navigate(2) },
                        shape = RoundedCornerShape(12.dp),
                    ) {
                        Text(stringResource(R.string.models))
                    }
                }
            }
        }

        // Secondary New Chat action (tonal/outlined hierarchy distinct from primary Open Chat)
        item {
            OutlinedButton(
                onClick = {
                    vm.createConversation(title)
                    navigate(1)
                },
                enabled = s.connected && !s.busy && !s.generating,
                shape = RoundedCornerShape(14.dp),
                border = BorderStroke(1.dp, palette.accent.copy(alpha = 0.5f)),
                colors =
                    ButtonDefaults.outlinedButtonColors(
                        containerColor = palette.accentSoft,
                        contentColor = palette.textPrimary,
                    ),
                modifier = Modifier.fillMaxWidth().height(46.dp).testTag("home_new"),
            ) {
                Icon(Icons.Default.Add, null, tint = palette.accent, modifier = Modifier.size(19.dp))
                Spacer(Modifier.width(8.dp))
                Text(title, style = MaterialTheme.typography.titleSmall)
            }
        }

        item {
            OmniSectionHeader(
                title = stringResource(R.string.recent),
                icon = Icons.Default.History,
                modifier = Modifier.padding(top = 4.dp),
            )
        }

        if (s.conversations.isEmpty()) {
            item {
                OmniCard(containerColor = palette.surface) {
                    Text(
                        stringResource(R.string.no_conversations),
                        style = MaterialTheme.typography.bodySmall,
                        color = palette.textMuted,
                    )
                }
            }
        } else {
            items(s.conversations.take(8), key = { it.id }) { conv ->
                val modelLabel = s.models.firstOrNull { it.id == conv.modelId }?.name
                val relTime = formatRelativeTime(conv.updatedAt ?: conv.createdAt)
                val displayTitle =
                    conv.title
                        .takeUnless(::isDefaultConversationTitle)
                        ?: conv.lastMessagePreview?.takeIf { it.isNotBlank() }
                        ?: conv.title.ifBlank { title }
                Surface(
                    onClick = {
                        vm.openConversation(conv.id)
                        navigate(1)
                    },
                    shape = RoundedCornerShape(14.dp),
                    color = palette.surfaceElevated,
                    border = BorderStroke(1.dp, palette.border),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Surface(
                            shape = RoundedCornerShape(10.dp),
                            color = palette.accentSoft,
                            modifier = Modifier.size(36.dp),
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Icon(
                                    Icons.AutoMirrored.Filled.Chat,
                                    contentDescription = null,
                                    tint = palette.accent,
                                    modifier = Modifier.size(18.dp),
                                )
                            }
                        }
                        Column(
                            modifier = Modifier.weight(1f),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Text(
                                displayTitle,
                                style = MaterialTheme.typography.titleSmall,
                                color = palette.textPrimary,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                if (!modelLabel.isNullOrBlank()) {
                                    BadgeChip(text = modelLabel)
                                }
                                if (!relTime.isNullOrBlank()) {
                                    Text(
                                        relTime,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = palette.textMuted,
                                        maxLines = 1,
                                    )
                                }
                            }
                        }
                        Icon(
                            Icons.AutoMirrored.Filled.KeyboardArrowRight,
                            contentDescription = null,
                            tint = palette.textMuted,
                            modifier = Modifier.size(20.dp),
                        )
                    }
                }
            }
        }
    }

    if (showAudioSheet) {
        AudioStudioBottomSheet(
            s = s,
            vm = vm,
            onDismiss = { showAudioSheet = false },
            onOpenSettings = {
                showAudioSheet = false
                navigate(3)
            },
        )
    }

    activeStudioSheet?.let { studioKey ->
        RemoteStudioInfoSheet(
            studioKey = studioKey,
            s = s,
            onDismiss = { activeStudioSheet = null },
            onOpenSettings = {
                activeStudioSheet = null
                navigate(3)
            },
        )
    }
}

@Composable
private fun StudioQuickCard(
    icon: ImageVector,
    title: String,
    subtitle: String,
    accent: Color,
    online: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val palette = LocalOmniPalette.current
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(14.dp),
        color = palette.surfaceElevated,
        border = BorderStroke(1.dp, palette.border),
        modifier = modifier,
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 11.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Surface(
                shape = RoundedCornerShape(10.dp),
                color = accent.copy(alpha = if (online) 0.16f else 0.08f),
                modifier = Modifier.size(34.dp),
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(
                        icon,
                        contentDescription = null,
                        tint = if (online) accent else palette.textMuted,
                        modifier = Modifier.size(18.dp),
                    )
                }
            }
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    title,
                    style = MaterialTheme.typography.titleSmall,
                    color = palette.textPrimary,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    subtitle,
                    style = MaterialTheme.typography.labelSmall,
                    color = palette.textMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun DashboardMetricCard(
    icon: ImageVector,
    label: String,
    value: String,
    caption: String,
    accent: Color,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val palette = LocalOmniPalette.current
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(16.dp),
        color = palette.surfaceElevated,
        border = BorderStroke(1.dp, palette.border),
        modifier = modifier,
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(icon, null, tint = accent, modifier = Modifier.size(16.dp))
                Text(
                    label,
                    style = MaterialTheme.typography.labelMedium,
                    color = palette.textSecondary,
                    maxLines = 1,
                )
            }
            Text(
                value,
                style =
                    (if (value.length > 10) MaterialTheme.typography.titleMedium
                        else MaterialTheme.typography.titleLarge)
                        .tabular(),
                color = palette.textPrimary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                caption,
                style = MaterialTheme.typography.labelSmall,
                color = palette.textMuted,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun ChatScreen(s: UiState, vm: OmniViewModel) {
    val palette = LocalOmniPalette.current
    val title = stringResource(R.string.new_chat)
    var rename by remember { mutableStateOf(false) }
    var remove by remember { mutableStateOf(false) }
    var edit by remember { mutableStateOf("") }
    var showParams by remember { mutableStateOf(false) }
    var showThreadsSheet by remember { mutableStateOf(false) }

    val activeConv = s.conversations.firstOrNull { it.id == s.selectedConversation }
    val activeConvLabel =
        if (activeConv == null) stringResource(R.string.choose_conversation)
        else
            activeConv.title
                .takeUnless(::isDefaultConversationTitle)
                ?: activeConv.lastMessagePreview?.takeIf { it.isNotBlank() }
                ?: activeConv.title.ifBlank { title }
    val activeModelObj = s.models.firstOrNull { it.id == s.selectedModel }
    val activeModelSubtitle =
        if (activeModelObj != null) {
            "${activeModelObj.name} · ${formatEngineBadge(activeModelObj.backend)}"
        } else {
            stringResource(R.string.choose_model)
        }

    Column(Modifier.fillMaxSize()) {
        // Consolidated Single-Row Compact Chat Toolbar
        Surface(
            color = palette.surface,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Surface(
                    onClick = { showThreadsSheet = true },
                    enabled = !s.generating,
                    shape = RoundedCornerShape(12.dp),
                    color = palette.surfaceInput,
                    border = BorderStroke(1.dp, palette.border),
                    modifier = Modifier.weight(1f).testTag("chat_selector"),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Column(
                            modifier = Modifier.weight(1f),
                            verticalArrangement = Arrangement.spacedBy(1.dp),
                        ) {
                            Text(
                                text = activeConvLabel,
                                style = MaterialTheme.typography.labelLarge,
                                color =
                                    if (activeConv != null) palette.textPrimary
                                    else palette.textMuted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                text = activeModelSubtitle,
                                style = MaterialTheme.typography.labelSmall,
                                color = palette.textSecondary,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        Icon(
                            Icons.Default.UnfoldMore,
                            contentDescription = stringResource(R.string.chat_threads_sheet),
                            tint = palette.textMuted,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
                IconButton(
                    onClick = { vm.createConversation(title) },
                    enabled = s.connected && !s.busy && !s.generating,
                    modifier = Modifier.size(36.dp).testTag("new_chat"),
                ) {
                    Icon(Icons.Default.Add, title, tint = palette.accent, modifier = Modifier.size(20.dp))
                }
                IconButton(
                    onClick = { showParams = true },
                    enabled = !s.generating,
                    modifier = Modifier.size(36.dp).testTag("chat_params"),
                ) {
                    Icon(
                        Icons.Default.Tune,
                        stringResource(R.string.quick_params),
                        tint = palette.textSecondary,
                        modifier = Modifier.size(18.dp),
                    )
                }
                IconButton(
                    onClick = { remove = true },
                    enabled = s.selectedConversation != null && !s.generating && !s.busy,
                    modifier = Modifier.size(36.dp),
                ) {
                    Icon(
                        Icons.Default.Delete,
                        stringResource(R.string.delete),
                        tint = palette.textSecondary,
                        modifier = Modifier.size(18.dp),
                    )
                }
            }
        }
        HorizontalDivider(color = palette.border)

        if (s.models.isEmpty()) {
            Text(
                stringResource(R.string.no_models),
                Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                style = MaterialTheme.typography.bodySmall,
                color = palette.textSecondary,
            )
        }

        val messages =
            s.messages.filterNot { it.generationId != null && it.generationId == s.generation?.id }
        val scroll = androidx.compose.foundation.lazy.rememberLazyListState()
        val viewportHeight by
            remember(scroll) { derivedStateOf { scroll.layoutInfo.viewportSize.height } }
        val isNearBottom by
            remember(scroll) {
                derivedStateOf {
                    val info = scroll.layoutInfo
                    val total = info.totalItemsCount
                    if (total == 0) true
                    else {
                        val lastVisible = info.visibleItemsInfo.lastOrNull()
                        lastVisible == null || lastVisible.index >= total - 2
                    }
                }
            }
        LaunchedEffect(messages.size, s.generation?.id) {
            val count = messages.size + if (s.generation != null) 1 else 0
            if (count > 0) scroll.scrollToItem(count - 1)
        }
        LaunchedEffect(s.generation?.sequence, viewportHeight) {
            val count = messages.size + if (s.generation != null) 1 else 0
            if (count <= 0 || scroll.isScrollInProgress || !isNearBottom) return@LaunchedEffect
            val info = scroll.layoutInfo
            val lastVisible = info.visibleItemsInfo.lastOrNull()
            if (lastVisible != null && lastVisible.index == count - 1) {
                val overflow = (lastVisible.offset + lastVisible.size) - info.viewportEndOffset
                if (overflow > 0) scroll.scrollBy(overflow.toFloat())
            } else {
                scroll.scrollToItem(count - 1)
            }
        }

        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth().padding(horizontal = 12.dp).testTag("messages"),
            state = scroll,
            verticalArrangement = Arrangement.spacedBy(12.dp),
            contentPadding = PaddingValues(vertical = 14.dp),
        ) {
            itemsIndexed(
                items = messages,
                key = { index, message -> "${index}_${message.id}" },
            ) { _, message ->
                MessageBubble(
                    role = message.role,
                    content = message.content,
                    modelName = message.modelName,
                    statistics = message.statistics,
                    reasoningContent = message.reasoningContent,
                    isStreaming = false,
                )
            }
            s.generation?.let { job ->
                val hasVisibleText = job.content.isNotBlank() || job.reasoningContent.isNotBlank()
                if (job.state == "failed" && !hasVisibleText) {
                    val errCode = job.errorCode ?: "model_load_failed"
                    item {
                        Surface(
                            color = palette.dangerSoft,
                            border = BorderStroke(1.dp, palette.danger.copy(alpha = 0.45f)),
                            shape = RoundedCornerShape(16.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(
                                Modifier.padding(14.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Text(
                                    stringResource(errorMessageRes(errCode), errCode),
                                    color = palette.textPrimary,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                                FilledTonalButton(
                                    onClick = { remove = true },
                                    enabled = s.selectedConversation != null && !s.busy,
                                    shape = RoundedCornerShape(10.dp),
                                    colors =
                                        ButtonDefaults.filledTonalButtonColors(
                                            containerColor = palette.dangerSoft,
                                            contentColor = palette.danger,
                                        ),
                                ) {
                                    Icon(Icons.Default.Delete, null, modifier = Modifier.size(16.dp))
                                    Spacer(Modifier.width(6.dp))
                                    Text(stringResource(R.string.delete))
                                }
                            }
                        }
                    }
                } else if (hasVisibleText || !job.terminal) {
                    item {
                        MessageBubble(
                            role = "assistant",
                            content = job.content,
                            modelName = job.modelName,
                            statistics = job.statistics(),
                            reasoningContent = job.reasoningContent,
                            isStreaming = !job.terminal,
                        )
                    }
                }
            }
            if (s.selectedConversation == null) {
                item {
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(vertical = 48.dp, horizontal = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Icon(
                            painterResource(R.drawable.ic_omnicore),
                            contentDescription = null,
                            modifier = Modifier.size(48.dp),
                            tint = Color.Unspecified,
                        )
                        Text(
                            stringResource(R.string.no_conversations),
                            style = MaterialTheme.typography.titleMedium,
                            color = palette.textPrimary,
                        )
                        Text(
                            stringResource(R.string.chat_empty_hint),
                            style = MaterialTheme.typography.bodySmall,
                            color = palette.textSecondary,
                        )
                    }
                }
            } else if (messages.isEmpty() && s.generation == null) {
                item {
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(vertical = 48.dp, horizontal = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Icon(
                            painterResource(R.drawable.ic_omnicore),
                            contentDescription = null,
                            modifier = Modifier.size(44.dp),
                            tint = Color.Unspecified,
                        )
                        Text(
                            stringResource(R.string.chat_empty_hint),
                            style = MaterialTheme.typography.bodyMedium,
                            color = palette.textSecondary,
                        )
                    }
                }
            }
        }

        // Active Generation Progress Indicator (only shown while actively running/loading;
        // completed metrics live directly underneath the assistant message bubble).
        s.generation?.takeIf { !it.terminal }?.let { job ->
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                CircularProgressIndicator(
                    modifier = Modifier.size(13.dp),
                    strokeWidth = 2.dp,
                    color = palette.accent,
                )
                Text(
                    stringResource(
                        when (job.state) {
                            "queued" -> R.string.queued
                            "loading" -> R.string.loading_model
                            else -> R.string.running
                        }
                    ) + (job.tokensPerSecond?.let { " · %.1f tok/s".format(it) } ?: ""),
                    style = MaterialTheme.typography.labelSmall.tabular(),
                    color = palette.textSecondary,
                    modifier = Modifier.testTag("generation_status"),
                )
            }
        }

        // Modern Rounded Composer Input Bar
        Surface(
            color = palette.canvas,
            modifier = Modifier.fillMaxWidth().imePadding(),
        ) {
            Surface(
                shape = RoundedCornerShape(24.dp),
                color = palette.surfaceInput,
                border = BorderStroke(1.dp, palette.borderStrong),
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Row(
                    modifier = Modifier.padding(start = 6.dp, end = 6.dp, top = 4.dp, bottom = 4.dp),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    TextField(
                        value = s.draft,
                        onValueChange = vm::draft,
                        placeholder = {
                            Text(
                                stringResource(R.string.composer),
                                style = MaterialTheme.typography.bodyMedium,
                                color = palette.textMuted,
                            )
                        },
                        colors =
                            TextFieldDefaults.colors(
                                focusedContainerColor = Color.Transparent,
                                unfocusedContainerColor = Color.Transparent,
                                disabledContainerColor = Color.Transparent,
                                focusedIndicatorColor = Color.Transparent,
                                unfocusedIndicatorColor = Color.Transparent,
                                disabledIndicatorColor = Color.Transparent,
                                focusedTextColor = palette.textPrimary,
                                unfocusedTextColor = palette.textPrimary,
                                cursorColor = palette.accent,
                            ),
                        modifier = Modifier.weight(1f).heightIn(max = 140.dp).testTag("composer"),
                        maxLines = 5,
                        enabled = !s.generating && !s.busy,
                    )
                    if (s.generating) {
                        FilledIconButton(
                            onClick = vm::cancel,
                            enabled = s.connected,
                            colors =
                                IconButtonDefaults.filledIconButtonColors(
                                    containerColor = palette.danger,
                                    contentColor = Color.White,
                                ),
                            modifier = Modifier.padding(bottom = 4.dp).size(42.dp).testTag("stop"),
                        ) {
                            Icon(Icons.Default.Stop, stringResource(R.string.stop), Modifier.size(20.dp))
                        }
                    } else {
                        val canSend = s.connected && !s.busy && s.draft.isNotBlank()
                        FilledIconButton(
                            onClick = vm::send,
                            enabled = canSend,
                            colors =
                                IconButtonDefaults.filledIconButtonColors(
                                    containerColor = palette.accent,
                                    contentColor = Color.White,
                                    disabledContainerColor = palette.surfaceElevated,
                                    disabledContentColor = palette.textMuted,
                                ),
                            modifier = Modifier.padding(bottom = 4.dp).size(42.dp).testTag("send"),
                        ) {
                            Icon(
                                Icons.AutoMirrored.Filled.Send,
                                stringResource(R.string.send),
                                Modifier.size(19.dp),
                            )
                        }
                    }
                }
            }
        }
    }

    if (showThreadsSheet) {
        ModalBottomSheet(
            onDismissRequest = { showThreadsSheet = false },
            containerColor = palette.surface,
        ) {
            Column(
                modifier =
                    Modifier.fillMaxWidth()
                        .verticalScroll(rememberScrollState())
                        .padding(horizontal = 16.dp, vertical = 6.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                OmniSectionHeader(
                    title = stringResource(R.string.chat_threads_sheet),
                    icon = Icons.AutoMirrored.Filled.Chat,
                )

                // Quick actions for active conversation
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            edit = activeConv?.title.orEmpty()
                            showThreadsSheet = false
                            rename = true
                        },
                        enabled = s.selectedConversation != null && !s.generating && !s.busy,
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 6.dp),
                        modifier = Modifier.weight(1.15f),
                    ) {
                        Icon(Icons.Default.Edit, null, modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            stringResource(R.string.rename),
                            style = MaterialTheme.typography.labelSmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    OutlinedButton(
                        onClick = {
                            vm.refresh()
                            showThreadsSheet = false
                        },
                        enabled = !s.busy,
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 6.dp),
                        modifier = Modifier.weight(0.95f).testTag("refresh_chat"),
                    ) {
                        Icon(Icons.Default.Refresh, null, modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            stringResource(R.string.refresh),
                            style = MaterialTheme.typography.labelSmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    OutlinedButton(
                        onClick = {
                            showThreadsSheet = false
                            remove = true
                        },
                        enabled = s.selectedConversation != null && !s.generating && !s.busy,
                        shape = RoundedCornerShape(10.dp),
                        border =
                            BorderStroke(
                                1.dp,
                                if (s.selectedConversation != null && !s.generating && !s.busy)
                                    palette.danger.copy(alpha = 0.45f)
                                else palette.border,
                            ),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = palette.danger),
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 6.dp),
                        modifier = Modifier.weight(0.9f).testTag("sheet_delete_conversation"),
                    ) {
                        Icon(Icons.Default.Delete, null, modifier = Modifier.size(14.dp))
                        Spacer(Modifier.width(4.dp))
                        Text(
                            stringResource(R.string.delete),
                            style = MaterialTheme.typography.labelSmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }

                // Model picker with clean non-truncated badges
                Text(
                    stringResource(R.string.chat_model_section),
                    style = MaterialTheme.typography.labelLarge,
                    color = palette.textSecondary,
                )
                if (s.models.isEmpty()) {
                    Text(
                        stringResource(R.string.no_models),
                        style = MaterialTheme.typography.bodySmall,
                        color = palette.textMuted,
                    )
                } else {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        s.models.forEach { m ->
                            val selected = m.id == s.selectedModel
                            Surface(
                                onClick = {
                                    vm.selectModel(m.id)
                                    showThreadsSheet = false
                                },
                                shape = RoundedCornerShape(12.dp),
                                color = if (selected) palette.accentSoft else palette.surfaceInput,
                                border =
                                    BorderStroke(
                                        1.dp,
                                        if (selected) palette.accent else palette.border,
                                    ),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text(
                                            m.name,
                                            style = MaterialTheme.typography.bodyMedium,
                                            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                            color = palette.textPrimary,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            BadgeChip(text = formatEngineBadge(m.backend))
                                            m.quantization?.takeIf { it.isNotBlank() }?.let { q ->
                                                BadgeChip(text = q)
                                            }
                                        }
                                    }
                                    if (selected) {
                                        Icon(
                                            Icons.Default.Check,
                                            contentDescription = null,
                                            tint = palette.accent,
                                            modifier = Modifier.size(18.dp),
                                        )
                                    }
                                }
                            }
                        }
                    }
                }

                HorizontalDivider(color = palette.border)

                // Conversation list with auto-derived titles & metadata
                Text(
                    stringResource(R.string.chat_threads_section),
                    style = MaterialTheme.typography.labelLarge,
                    color = palette.textSecondary,
                )
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    s.conversations.forEach { conv ->
                        val selected = conv.id == s.selectedConversation
                        val mName = s.models.firstOrNull { it.id == conv.modelId }?.name
                        val relTime = formatRelativeTime(conv.updatedAt ?: conv.createdAt)
                        val rowTitle =
                            conv.title
                                .takeUnless(::isDefaultConversationTitle)
                                ?: conv.lastMessagePreview?.takeIf { it.isNotBlank() }
                                ?: conv.title.ifBlank { title }
                        Surface(
                            onClick = {
                                vm.openConversation(conv.id)
                                showThreadsSheet = false
                            },
                            shape = RoundedCornerShape(12.dp),
                            color = if (selected) palette.accentSoft else palette.surfaceInput,
                            border =
                                BorderStroke(
                                    1.dp,
                                    if (selected) palette.accent else palette.border,
                                ),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Column(
                                    modifier = Modifier.weight(1f),
                                    verticalArrangement = Arrangement.spacedBy(3.dp),
                                ) {
                                    Text(
                                        rowTitle,
                                        style = MaterialTheme.typography.bodyMedium,
                                        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                        color = palette.textPrimary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        if (!mName.isNullOrBlank()) {
                                            BadgeChip(text = mName)
                                        }
                                        if (!relTime.isNullOrBlank()) {
                                            Text(
                                                relTime,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = palette.textMuted,
                                            )
                                        }
                                    }
                                }
                                if (selected) {
                                    Icon(
                                        Icons.Default.Check,
                                        contentDescription = null,
                                        tint = palette.accent,
                                        modifier = Modifier.size(18.dp),
                                    )
                                }
                            }
                        }
                    }
                }
                Spacer(Modifier.height(24.dp))
            }
        }
    }

    if (showParams) {
        ModalBottomSheet(
            onDismissRequest = { showParams = false },
            containerColor = palette.surface,
        ) {
            Column(
                modifier =
                    Modifier.fillMaxWidth()
                        .verticalScroll(rememberScrollState())
                        .padding(horizontal = 16.dp, vertical = 8.dp),
            ) {
                GenerationSettings(s, vm) { showParams = false }
                Spacer(Modifier.height(24.dp))
            }
        }
    }

    if (rename) {
        AlertDialog(
            onDismissRequest = { rename = false },
            title = { Text(stringResource(R.string.rename)) },
            text = {
                OutlinedTextField(
                    edit,
                    { edit = it.take(256) },
                    label = { Text(stringResource(R.string.conversation_title)) },
                    shape = RoundedCornerShape(12.dp),
                    singleLine = true,
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        s.selectedConversation?.let { vm.rename(it, edit) }
                        rename = false
                    },
                    enabled = edit.isNotBlank(),
                ) {
                    Text(stringResource(R.string.save))
                }
            },
            dismissButton = {
                TextButton(onClick = { rename = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }

    if (remove) {
        ConfirmDialog(R.string.delete_chat, { remove = false }) {
            s.selectedConversation?.let(vm::delete)
            remove = false
        }
    }
}

@Suppress("DEPRECATION")
@Composable
internal fun MessageBubble(
    role: String,
    content: String,
    modelName: String? = null,
    statistics: GenerationStatistics? = null,
    reasoningContent: String = "",
    isStreaming: Boolean = false,
) {
    val palette = LocalOmniPalette.current
    val clipboard = LocalClipboardManager.current
    var copied by remember(content) { mutableStateOf(false) }

    LaunchedEffect(copied) {
        if (copied) {
            delay(1600)
            copied = false
        }
    }

    if (role == "user") {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.End,
        ) {
            Surface(
                shape = RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp, bottomStart = 18.dp, bottomEnd = 6.dp),
                color = palette.userBubble,
                border = BorderStroke(1.dp, palette.userBubbleBorder),
                modifier = Modifier.widthIn(max = 310.dp),
            ) {
                Text(
                    text = content,
                    style = MaterialTheme.typography.bodyLarge,
                    color = palette.textPrimary,
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                )
            }
        }
    } else {
        Surface(
            shape = RoundedCornerShape(16.dp),
            color = palette.assistantBubble,
            border = BorderStroke(1.dp, palette.border),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 11.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Surface(
                        shape = CircleShape,
                        color = palette.accentSoft,
                        modifier = Modifier.size(20.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(
                                Icons.Default.AutoAwesome,
                                contentDescription = null,
                                tint = palette.accent,
                                modifier = Modifier.size(12.dp),
                            )
                        }
                    }
                    Text(
                        modelName ?: stringResource(R.string.assistant),
                        modifier = Modifier.weight(1f),
                        style = MaterialTheme.typography.labelMedium,
                        color = palette.textSecondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (content.isNotBlank()) {
                        IconButton(
                            onClick = {
                                clipboard.setText(AnnotatedString(content))
                                copied = true
                            },
                            modifier = Modifier.size(28.dp),
                        ) {
                            Icon(
                                imageVector = if (copied) Icons.Default.Check else Icons.Default.ContentCopy,
                                contentDescription = stringResource(R.string.copy),
                                tint = if (copied) palette.success else palette.textMuted,
                                modifier = Modifier.size(15.dp),
                            )
                        }
                    }
                }

                if (reasoningContent.isNotBlank()) {
                    var expanded by remember { mutableStateOf(false) }
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = palette.surfaceInput,
                        border = BorderStroke(1.dp, palette.accentIndigo.copy(alpha = 0.35f)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(Modifier.padding(horizontal = 10.dp, vertical = 6.dp)) {
                            Surface(
                                onClick = { expanded = !expanded },
                                color = Color.Transparent,
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    modifier = Modifier.padding(vertical = 4.dp),
                                ) {
                                    Icon(
                                        Icons.Default.Psychology,
                                        contentDescription = null,
                                        tint = palette.accentIndigo,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Text(
                                        stringResource(R.string.reasoning),
                                        style = MaterialTheme.typography.labelMedium,
                                        color = palette.textSecondary,
                                        modifier = Modifier.weight(1f),
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    BadgeChip(text = "${reasoningContent.length} ch")
                                    Icon(
                                        if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                                        contentDescription = null,
                                        tint = palette.textMuted,
                                        modifier = Modifier.size(18.dp),
                                    )
                                }
                            }
                            AnimatedVisibility(visible = expanded) {
                                Column {
                                    HorizontalDivider(
                                        color = palette.border,
                                        modifier = Modifier.padding(vertical = 6.dp),
                                    )
                                    Text(
                                        reasoningContent,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = palette.textSecondary,
                                        modifier = Modifier.padding(bottom = 4.dp),
                                    )
                                }
                            }
                        }
                    }
                }

                if (content.isNotBlank()) {
                    MarkdownContent(
                        text = content,
                        isStreaming = isStreaming,
                        textColor = palette.textPrimary,
                    )
                }

                statistics?.let { GenerationDetails(it, isStreaming = isStreaming) }
            }
        }
    }
}

@Composable
private fun Choice(
    items: List<Pair<String, String>>,
    selected: String?,
    hint: String,
    select: (String) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    compact: Boolean = false,
) {
    val palette = LocalOmniPalette.current
    var expanded by remember { mutableStateOf(false) }
    Box(modifier) {
        Surface(
            onClick = { expanded = true },
            enabled = enabled && items.isNotEmpty(),
            shape = RoundedCornerShape(12.dp),
            color = palette.surfaceInput,
            border = BorderStroke(1.dp, palette.border),
            modifier = Modifier.fillMaxWidth().height(if (compact) 36.dp else 48.dp),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    items.find { it.first == selected }?.second ?: hint,
                    modifier = Modifier.weight(1f),
                    style =
                        if (compact) MaterialTheme.typography.labelLarge
                        else MaterialTheme.typography.bodyMedium,
                    color = if (selected != null) palette.textPrimary else palette.textMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Icon(
                    Icons.Default.ArrowDropDown,
                    contentDescription = null,
                    tint = palette.textSecondary,
                )
            }
        }
        DropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            modifier = Modifier.heightIn(max = 320.dp),
        ) {
            items.forEach { item ->
                DropdownMenuItem(
                    text = {
                        Text(
                            item.second,
                            fontWeight = if (item.first == selected) FontWeight.SemiBold else FontWeight.Normal,
                        )
                    },
                    onClick = {
                        expanded = false
                        select(item.first)
                    },
                )
            }
        }
    }
}

@Composable
private fun ModelsScreen(s: UiState, vm: OmniViewModel) {
    val palette = LocalOmniPalette.current
    var importing by remember { mutableStateOf(false) }
    var path by remember { mutableStateOf("") }
    var removing by remember { mutableStateOf<ModelInfo?>(null) }
    var engine by rememberSaveable { mutableStateOf("all") }
    var section by rememberSaveable { mutableStateOf("all") }
    val picker =
        rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            if (uri != null) vm.importModel(uri.toString())
        }

    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        contentPadding = PaddingValues(vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    stringResource(R.string.models),
                    Modifier.weight(1f),
                    style = MaterialTheme.typography.headlineSmall,
                    color = palette.textPrimary,
                )
                IconButton(onClick = vm::refresh, enabled = s.connected && !s.busy) {
                    Icon(
                        Icons.Default.Refresh,
                        stringResource(R.string.refresh),
                        tint = palette.textSecondary,
                    )
                }
            }
        }

        item {
            FilledTonalButton(
                onClick = {
                    if (s.localMode) picker.launch(arrayOf("*/*")) else importing = true
                },
                enabled = s.connected && !s.busy && !s.generating,
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth().height(46.dp).testTag("import_model_button"),
            ) {
                Icon(Icons.Default.FolderOpen, null, Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text(
                    stringResource(
                        if (s.localMode) R.string.import_local_model else R.string.import_model
                    )
                )
            }
        }

        if (s.importProgress != null) {
            item {
                OmniCard(borderColor = palette.accent.copy(alpha = 0.45f)) {
                    val pct = (s.importProgress * 100).toInt().coerceIn(0, 100)
                    Text(
                        stringResource(
                            R.string.importing_model_progress,
                            s.importingModelName.orEmpty(),
                            pct,
                        ),
                        style = MaterialTheme.typography.titleSmall.tabular(),
                        color = palette.textPrimary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    LinearProgressIndicator(
                        progress = { s.importProgress.coerceIn(0f, 1f) },
                        modifier = Modifier.fillMaxWidth().height(6.dp),
                        trackColor = palette.border,
                    )
                }
            }
        }

        if (!s.localMode) {
            item {
                Row(
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    listOf(
                            "all" to R.string.tab_all,
                            "registered" to R.string.tab_registered,
                            "hub" to R.string.tab_hub,
                        )
                        .forEach { (key, labelRes) ->
                            FilterChip(
                                selected = section == key,
                                onClick = { section = key },
                                label = { Text(stringResource(labelRes), maxLines = 1) },
                            )
                        }
                }
            }
            if (section == "all" || section == "hub") {
                item { ModelDownloads(s, vm) }
            }
        }

        if (s.localMode || section == "all" || section == "registered") {
            item {
                Choice(
                    items =
                        listOf("all" to stringResource(R.string.all_engines)) +
                            s.engines.map { it.info.id to it.info.id },
                    selected = engine,
                    hint = stringResource(R.string.engines),
                    select = { engine = it },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            if (s.models.isEmpty()) {
                item {
                    OmniCard(containerColor = palette.surface) {
                        Text(
                            stringResource(R.string.no_models),
                            style = MaterialTheme.typography.bodySmall,
                            color = palette.textMuted,
                        )
                    }
                }
            }
            items(s.models.filter { engine == "all" || it.backend == engine }, key = { it.id }) { model ->
                val isSelected = s.selectedModel == model.id
                val isLoaded = s.loadedModelId == model.id
                OmniCard(
                    borderColor =
                        if (isSelected) palette.accent.copy(alpha = 0.65f) else palette.border,
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.Top,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(
                                model.name,
                                style = MaterialTheme.typography.titleMedium,
                                color = palette.textPrimary,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                BadgeChip(
                                    text = model.backend,
                                    containerColor = palette.accentSoft,
                                    contentColor = palette.accent,
                                    borderColor = palette.accent.copy(alpha = 0.3f),
                                )
                                model.quantization?.takeIf { it.isNotBlank() }?.let {
                                    BadgeChip(text = it)
                                }
                                model.architecture?.takeIf { it.isNotBlank() }?.let {
                                    BadgeChip(text = it)
                                }
                                model.contextLength?.let {
                                    BadgeChip(text = "ctx ${formatCtx(it)}")
                                }
                                if (model.sizeBytes > 0L) {
                                    BadgeChip(text = size(model.sizeBytes))
                                }
                            }
                        }
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            if (isLoaded) {
                                StatusPill(
                                    label = stringResource(R.string.model_loaded_badge),
                                    dotColor = palette.success,
                                    backgroundColor = palette.successSoft,
                                )
                            } else if (isSelected) {
                                Icon(
                                    Icons.Default.CheckCircle,
                                    contentDescription = stringResource(R.string.selected_model),
                                    tint = palette.accent,
                                    modifier = Modifier.size(20.dp),
                                )
                            }
                            IconButton(
                                onClick = { removing = model },
                                enabled = s.connected && !s.busy && !s.generating,
                                modifier = Modifier.size(34.dp),
                            ) {
                                Icon(
                                    Icons.Default.DeleteOutline,
                                    stringResource(R.string.remove_entry),
                                    tint = palette.textMuted,
                                    modifier = Modifier.size(19.dp),
                                )
                            }
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            stringResource(
                                when (model.compatibility) {
                                    "tested" -> R.string.tested
                                    "load_verified" -> R.string.load_verified
                                    "unsupported" -> R.string.unsupported
                                    else -> R.string.unverified
                                }
                            ),
                            style = MaterialTheme.typography.labelSmall,
                            color =
                                when (model.compatibility) {
                                    "tested", "load_verified" -> palette.success
                                    "unsupported" -> palette.danger
                                    else -> palette.textMuted
                                },
                        )
                        Text(
                            "· ${stringResource(R.string.license)}: ${model.license ?: stringResource(R.string.unknown)}",
                            style = MaterialTheme.typography.labelSmall,
                            color = palette.textMuted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                    }

                    HorizontalDivider(color = palette.border)

                    FlowRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        FilledTonalButton(
                            onClick = { vm.selectModel(model.id) },
                            enabled = s.connected && !s.busy && !s.generating,
                            shape = RoundedCornerShape(10.dp),
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                        ) {
                            Text(
                                stringResource(
                                    if (isSelected) R.string.selected_model
                                    else R.string.choose_model
                                ),
                                style = MaterialTheme.typography.labelMedium,
                                maxLines = 1,
                            )
                        }
                        if (model.backend.startsWith("llama.cpp")) {
                            TextButton(
                                onClick = { vm.loadModel(model.id) },
                                enabled = s.connected && !s.busy && !s.generating,
                                contentPadding = PaddingValues(horizontal = 10.dp),
                            ) {
                                Text(
                                    stringResource(R.string.load),
                                    style = MaterialTheme.typography.labelMedium,
                                    maxLines = 1,
                                )
                            }
                        }
                        TextButton(
                            onClick = { vm.unloadModel(model.id) },
                            enabled = s.connected && !s.busy && !s.generating,
                            contentPadding = PaddingValues(horizontal = 10.dp),
                        ) {
                            Text(
                                stringResource(R.string.unload),
                                style = MaterialTheme.typography.labelMedium,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }

        item {
            OmniSectionHeader(
                title = stringResource(R.string.engines),
                icon = Icons.Default.DeveloperBoard,
                modifier = Modifier.padding(top = 6.dp),
            )
        }
        items(s.engines) { EngineCard(it) }
    }

    if (importing) {
        AlertDialog(
            onDismissRequest = { importing = false },
            title = { Text(stringResource(R.string.import_model)) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(stringResource(R.string.import_hint), style = MaterialTheme.typography.bodySmall)
                    OutlinedTextField(
                        path,
                        { path = it },
                        label = { Text(stringResource(R.string.backend_path)) },
                        shape = RoundedCornerShape(12.dp),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        vm.importModel(path)
                        importing = false
                    },
                    enabled = path.startsWith('/'),
                ) {
                    Text(stringResource(R.string.confirm))
                }
            },
            dismissButton = {
                TextButton(onClick = { importing = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }

    removing?.let { model ->
        ConfirmDialog(R.string.remove_model, { removing = null }) {
            vm.removeModel(model.id)
            removing = null
        }
    }
}

@Suppress("DEPRECATION")
@Composable
private fun SettingsScreen(s: UiState, vm: OmniViewModel, onLanguage: (String) -> Unit) {
    val palette = LocalOmniPalette.current
    val clipboard = LocalClipboardManager.current
    var url by remember(s.url) { mutableStateOf(s.url) }
    var token by remember { mutableStateOf("") }
    var tokenVisible by remember { mutableStateOf(false) }
    var clear by remember { mutableStateOf(false) }
    var trusted by remember(s.trustedLan) { mutableStateOf(s.trustedLan) }

    Column(
        modifier =
            Modifier.fillMaxSize()
                .imePadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text(
            stringResource(R.string.settings),
            style = MaterialTheme.typography.headlineSmall,
            color = palette.textPrimary,
        )

        // 1. Execution Mode Card
        OmniCard {
            OmniSectionHeader(
                title = stringResource(R.string.execution_mode),
                icon = Icons.Default.Memory,
            )
            Row(
                modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                ModeSelectCard(
                    title = stringResource(R.string.mode_on_device),
                    subtitle = stringResource(R.string.mode_on_device_sub),
                    icon = Icons.Default.PhoneAndroid,
                    selected = s.localMode,
                    enabled = !s.busy && !s.generating,
                    onClick = { vm.setLocalMode(true) },
                    modifier = Modifier.weight(1f).fillMaxHeight().testTag("mode_local"),
                )
                ModeSelectCard(
                    title = stringResource(R.string.mode_remote),
                    subtitle = stringResource(R.string.mode_remote_sub),
                    icon = Icons.Default.Dns,
                    selected = !s.localMode,
                    enabled = !s.busy && !s.generating,
                    onClick = { vm.setLocalMode(false) },
                    modifier = Modifier.weight(1f).fillMaxHeight().testTag("mode_remote"),
                )
            }
        }

        // 2. Backend Connection Card
        OmniCard {
            OmniSectionHeader(
                title = stringResource(R.string.connection_section),
                icon = Icons.Default.Lan,
            )
            Text(
                stringResource(R.string.connection_hint),
                style = MaterialTheme.typography.bodySmall,
                color = palette.textSecondary,
            )
            OutlinedTextField(
                value = url,
                onValueChange = { url = it },
                label = { Text(stringResource(R.string.backend_url)) },
                placeholder = { Text(stringResource(R.string.url_example)) },
                leadingIcon = { Icon(Icons.Default.Link, null, Modifier.size(18.dp)) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth().testTag("url"),
            )
            OutlinedTextField(
                value = token,
                onValueChange = { token = it },
                label = { Text(stringResource(R.string.api_token)) },
                supportingText = { Text(stringResource(R.string.token_hint)) },
                leadingIcon = { Icon(Icons.Default.Key, null, Modifier.size(18.dp)) },
                trailingIcon = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        IconButton(
                            onClick = {
                                val pasted = clipboard.getText()?.text.orEmpty().trim()
                                if (pasted.isNotEmpty()) token = pasted
                            },
                            modifier = Modifier.size(36.dp),
                        ) {
                            Icon(
                                Icons.Default.ContentPaste,
                                stringResource(R.string.paste),
                                modifier = Modifier.size(18.dp),
                            )
                        }
                        IconButton(
                            onClick = { tokenVisible = !tokenVisible },
                            modifier = Modifier.size(36.dp),
                        ) {
                            Icon(
                                if (tokenVisible) Icons.Default.VisibilityOff
                                else Icons.Default.Visibility,
                                stringResource(
                                    if (tokenVisible) R.string.hide_token else R.string.show_token
                                ),
                                modifier = Modifier.size(18.dp),
                            )
                        }
                    }
                },
                visualTransformation =
                    if (tokenVisible) VisualTransformation.None else PasswordVisualTransformation(),
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                modifier = Modifier.fillMaxWidth().testTag("token"),
            )
            if (s.hasToken) {
                StatusPill(
                    label = stringResource(R.string.token_saved),
                    dotColor = palette.success,
                    backgroundColor = palette.successSoft,
                )
            }
            HorizontalDivider(color = palette.border)
            SettingsSwitchRow(
                title = stringResource(R.string.trusted_lan),
                subtitle = stringResource(R.string.trusted_lan_sub),
                checked = trusted,
                onCheckedChange = { trusted = it },
                switchTag = "trusted_lan",
            )
            SettingsSwitchRow(
                title = stringResource(R.string.clear_token),
                subtitle = stringResource(R.string.clear_token_sub),
                checked = clear,
                onCheckedChange = { clear = it },
            )
            Button(
                onClick = {
                    vm.saveConnection(url, token, clear, trusted)
                    token = ""
                    clear = false
                },
                enabled = !s.busy && (!s.generating || !s.connected),
                shape = RoundedCornerShape(14.dp),
                modifier = Modifier.fillMaxWidth().height(50.dp).testTag("connect"),
            ) {
                Text(stringResource(R.string.connect), style = MaterialTheme.typography.titleMedium)
            }
        }

        // 2b. External Audio HTTP API Card (Web UI Parity)
        AudioExternalConfigCard(s = s, vm = vm)

        // 3. Appearance & Language Card
        OmniCard {
            OmniSectionHeader(
                title = stringResource(R.string.appearance_section),
                icon = Icons.Default.Palette,
            )
            Text(
                stringResource(R.string.theme),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Choice(
                items =
                    listOf(
                        "system" to stringResource(R.string.system),
                        "light" to stringResource(R.string.light),
                        "dark" to stringResource(R.string.dark),
                    ),
                selected = s.theme,
                hint = stringResource(R.string.theme),
                select = vm::setTheme,
                modifier = Modifier.fillMaxWidth(),
            )
            Text(
                stringResource(R.string.language),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Choice(
                items = listOf("en-US" to "English", "pl-PL" to "Polski"),
                selected = s.language,
                hint = stringResource(R.string.language),
                select = onLanguage,
                modifier = Modifier.fillMaxWidth(),
            )
        }

        // 4. Generation Parameters Card
        GenerationSettings(s, vm)

        // 5. About Card
        OmniCard(containerColor = palette.surface) {
            OmniSectionHeader(title = stringResource(R.string.about_section), icon = Icons.Default.Info)
            Text(
                stringResource(R.string.about, BuildConfig.VERSION_NAME),
                style = MaterialTheme.typography.bodySmall,
                color = palette.textSecondary,
            )
        }

        Spacer(Modifier.height(16.dp))
    }
}

@Composable
private fun ModeSelectCard(
    title: String,
    subtitle: String,
    icon: ImageVector,
    selected: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val palette = LocalOmniPalette.current
    Surface(
        onClick = onClick,
        enabled = enabled,
        shape = RoundedCornerShape(14.dp),
        color = if (selected) palette.accentSoft else palette.surfaceInput,
        border =
            BorderStroke(
                width = if (selected) 1.5.dp else 1.dp,
                color = if (selected) palette.accent else palette.border,
            ),
        modifier = modifier,
    ) {
        Column(
            modifier = Modifier.padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Icon(
                imageVector = icon,
                contentDescription = null,
                tint = if (selected) palette.accent else palette.textMuted,
                modifier = Modifier.size(20.dp),
            )
            Text(
                text = title,
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = subtitle,
                style = MaterialTheme.typography.labelSmall,
                color = palette.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun SettingsSwitchRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    switchTag: String? = null,
) {
    val palette = LocalOmniPalette.current
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, style = MaterialTheme.typography.bodyMedium, color = palette.textPrimary)
            Text(subtitle, style = MaterialTheme.typography.bodySmall, color = palette.textMuted)
        }
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            modifier = if (switchTag != null) Modifier.testTag(switchTag) else Modifier,
        )
    }
}

@Suppress("DEPRECATION")
@Composable
private fun DiagnosticsScreen(s: UiState, vm: OmniViewModel) {
    val palette = LocalOmniPalette.current
    val clipboard = LocalClipboardManager.current
    var copiedReport by remember { mutableStateOf(false) }

    val statusRes =
        when {
            s.localMode && s.connected -> R.string.local_ready
            s.connectionStatus == ConnectionStatus.Connected -> R.string.connected
            s.connectionStatus == ConnectionStatus.Connecting -> R.string.connecting
            s.connectionStatus == ConnectionStatus.Unauthorized -> R.string.auth_failed
            else -> R.string.disconnected
        }
    val (dotColor, bgColor) =
        when {
            (s.localMode && s.connected) || s.connectionStatus == ConnectionStatus.Connected ->
                palette.success to palette.successSoft
            s.connectionStatus == ConnectionStatus.Connecting ->
                palette.warning to palette.warningSoft
            s.connectionStatus == ConnectionStatus.Unauthorized ->
                palette.danger to palette.dangerSoft
            else -> palette.textMuted to palette.surfaceInput
        }

    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        contentPadding = PaddingValues(vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Text(
                stringResource(R.string.diagnostics),
                style = MaterialTheme.typography.headlineSmall,
                color = palette.textPrimary,
            )
        }

        // Health & Connection Card
        item {
            OmniCard {
                OmniSectionHeader(
                    title = stringResource(R.string.connection_section),
                    icon = Icons.Default.MonitorHeart,
                    trailing = {
                        StatusPill(
                            label = stringResource(statusRes),
                            dotColor = dotColor,
                            backgroundColor = bgColor,
                        )
                    },
                )
                Text(
                    stringResource(R.string.diagnostics_hint),
                    style = MaterialTheme.typography.bodySmall,
                    color = palette.textSecondary,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    BadgeChip(text = stringResource(R.string.app_version_label, BuildConfig.VERSION_NAME))
                    if (!s.localMode && s.url.isNotBlank()) {
                        BadgeChip(text = s.url)
                    }
                }
                Text(
                    stringResource(
                        R.string.api_version,
                        s.health?.version.orEmpty().ifBlank { BuildConfig.VERSION_NAME },
                        s.health?.databaseVersion ?: 0,
                    ),
                    style = MaterialTheme.typography.labelMedium.tabular(),
                    color = palette.textSecondary,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Button(
                        onClick = vm::connect,
                        enabled = !s.busy,
                        shape = RoundedCornerShape(12.dp),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(
                            stringResource(
                                if (s.localMode) R.string.refresh else R.string.reconnect
                            ),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    OutlinedButton(
                        onClick = {
                            clipboard.setText(AnnotatedString(vm.diagnosticReportText()))
                            copiedReport = true
                        },
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, palette.borderStrong),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp),
                        modifier = Modifier.weight(1f).testTag("export_diagnostics"),
                    ) {
                        Icon(
                            if (copiedReport) Icons.Default.Check else Icons.Default.ContentCopy,
                            contentDescription = null,
                            modifier = Modifier.size(15.dp),
                        )
                        Spacer(Modifier.width(5.dp))
                        Text(
                            stringResource(
                                if (copiedReport) R.string.diagnostics_copied
                                else R.string.export_diagnostics
                            ),
                            style = MaterialTheme.typography.labelLarge,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }

        if (s.generation != null || s.diagnostics.jobs.isNotEmpty()) {
            item {
                OmniCard {
                    OmniSectionHeader(
                        title = stringResource(R.string.current_job),
                        icon = Icons.Default.Bolt,
                    )
                    val shownJobs = s.diagnostics.jobs.take(4)
                    if (shownJobs.isEmpty()) {
                        s.generation?.let { record ->
                            Text(
                                "${record.id.take(12)} · ${record.state}",
                                style = MaterialTheme.typography.bodySmall.tabular(),
                                color = palette.textPrimary,
                            )
                        }
                    } else {
                        shownJobs.forEach { job ->
                            val stateColor =
                                when (job.state) {
                                    "completed" -> palette.success
                                    "running", "queued", "loading" -> palette.accent
                                    "cancelled" -> palette.warning
                                    else -> palette.danger
                                }
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    job.id.take(16),
                                    style = MaterialTheme.typography.labelMedium.tabular(),
                                    color = palette.textSecondary,
                                )
                                BadgeChip(
                                    text = job.state + (job.errorCode?.let { " · $it" } ?: ""),
                                    containerColor = stateColor.copy(alpha = 0.16f),
                                    contentColor = stateColor,
                                    borderColor = stateColor.copy(alpha = 0.35f),
                                )
                            }
                        }
                    }
                }
            }
        }

        item {
            OmniSectionHeader(
                title = stringResource(R.string.engines),
                icon = Icons.Default.DeveloperBoard,
            )
        }

        items(s.engines) { EngineCard(it) }
    }
}

@Composable
private fun EngineCard(record: EngineDiagnostic) {
    val palette = LocalOmniPalette.current
    OmniCard {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                val engineTitle =
                    if (record.info.id == "llama.cpp-android") "llama.cpp (Android)"
                    else record.info.id
                Text(
                    engineTitle,
                    style = MaterialTheme.typography.titleMedium,
                    color = palette.textPrimary,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    record.info.version ?: stringResource(R.string.unknown),
                    style = MaterialTheme.typography.labelSmall,
                    color = palette.textMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusPill(
                label =
                    stringResource(
                        if (record.info.available) R.string.available else R.string.unavailable
                    ),
                dotColor = if (record.info.available) palette.success else palette.danger,
                backgroundColor =
                    if (record.info.available) palette.successSoft else palette.dangerSoft,
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth().height(IntrinsicSize.Max),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            TelemetryTile(
                label = stringResource(R.string.ram),
                value = record.info.resources.ram?.let(::size) ?: "—",
                modifier = Modifier.weight(1f).fillMaxHeight(),
            )
            TelemetryTile(
                label = stringResource(R.string.vram),
                value =
                    record.info.resources.vram?.let(::size)
                        ?: if (record.vulkan?.unifiedMemory == true)
                            stringResource(R.string.unified_memory_not_vram)
                        else "—",
                modifier = Modifier.weight(1f).fillMaxHeight(),
            )
        }

        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                stringResource(R.string.gpu),
                style = MaterialTheme.typography.labelSmall,
                color = palette.textMuted,
            )
            Text(
                record.gpuDevices.joinToString().ifBlank { stringResource(R.string.none) },
                style = MaterialTheme.typography.bodySmall,
                color = palette.textPrimary,
            )
        }

        record.vulkan?.let { vk ->
            HorizontalDivider(color = palette.border)
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                vk.apiVersion?.let { ver ->
                    BadgeChip(text = "Vulkan $ver · L${vk.hardwareLevel ?: 0}")
                }
                vk.vendor?.let { v -> BadgeChip(text = v) }
                if (vk.activeLayers > 0) {
                    BadgeChip(
                        text = "${stringResource(R.string.offloaded_layers)}: ${vk.activeLayers}",
                        containerColor = palette.successSoft,
                        contentColor = palette.success,
                        borderColor = palette.success.copy(alpha = 0.35f),
                    )
                }
                vk.fallbackReason?.let { fb ->
                    BadgeChip(
                        text = "${stringResource(R.string.cpu_fallback)} ($fb)",
                        containerColor = palette.warningSoft,
                        contentColor = palette.warning,
                        borderColor = palette.warning.copy(alpha = 0.35f),
                    )
                }
            }
        }
    }
}

@Composable
private fun TelemetryTile(label: String, value: String, modifier: Modifier = Modifier) {
    val palette = LocalOmniPalette.current
    val isDescriptive = value.length > 16
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = palette.surfaceInput,
        border = BorderStroke(1.dp, palette.border),
        modifier = modifier,
    ) {
        Column(
            modifier = Modifier.padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(label, style = MaterialTheme.typography.labelSmall, color = palette.textMuted)
            Text(
                value,
                style =
                    if (isDescriptive) MaterialTheme.typography.bodySmall
                    else MaterialTheme.typography.titleSmall.tabular(),
                color = palette.textPrimary,
                maxLines = 4,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun AudioExternalConfigCard(s: UiState, vm: OmniViewModel) {
    val palette = LocalOmniPalette.current
    val cfg = s.audioConfig
    var extUrl by remember(cfg?.externalUrl) { mutableStateOf(cfg?.externalUrl.orEmpty()) }
    var apiStyle by remember(cfg?.apiStyle) { mutableStateOf(cfg?.apiStyle ?: "auto") }
    var allowPrivate by remember(cfg?.allowPrivateNetwork) {
        mutableStateOf(cfg?.allowPrivateNetwork ?: false)
    }

    OmniCard {
        OmniSectionHeader(
            title = stringResource(R.string.audio_api_section),
            icon = Icons.Default.GraphicEq,
        )
        Text(
            stringResource(R.string.audio_api_desc),
            style = MaterialTheme.typography.bodySmall,
            color = palette.textSecondary,
        )

        if (s.localMode || !s.connected) {
            Text(
                stringResource(R.string.audio_remote_only_hint),
                style = MaterialTheme.typography.bodySmall,
                color = palette.textMuted,
            )
        } else {
            val st = cfg?.status
            val runtimeSuffix =
                listOfNotNull(
                        st?.activeDevice?.uppercase(),
                        st?.memoryMode,
                    )
                    .joinToString(" · ")
            val statusText =
                when {
                    cfg?.externalUrl.isNullOrBlank() -> stringResource(R.string.audio_status_unset)
                    st?.available == true ->
                        stringResource(
                            R.string.audio_status_ready,
                            runtimeSuffix.ifBlank { cfg.externalUrl.orEmpty() },
                        )
                    else ->
                        stringResource(
                            R.string.audio_status_offline,
                            st?.errorDetail ?: st?.errorCode ?: "offline",
                        )
                }
            val (dotColor, bgColor) =
                when {
                    cfg?.externalUrl.isNullOrBlank() -> palette.textMuted to palette.surfaceInput
                    st?.available == true -> palette.success to palette.successSoft
                    else -> palette.danger to palette.dangerSoft
                }
            StatusPill(label = statusText, dotColor = dotColor, backgroundColor = bgColor)

            OutlinedTextField(
                value = extUrl,
                onValueChange = { extUrl = it },
                label = { Text(stringResource(R.string.audio_api_url)) },
                placeholder = { Text(stringResource(R.string.audio_api_url_placeholder)) },
                leadingIcon = { Icon(Icons.Default.Link, null, Modifier.size(18.dp)) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth().testTag("audio_ext_url"),
            )

            Text(
                stringResource(R.string.audio_api_style),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf(
                        "auto" to R.string.audio_style_auto,
                        "generic" to R.string.audio_style_generic,
                        "openai" to R.string.audio_style_openai,
                    )
                    .forEach { (key, labelRes) ->
                        FilterChip(
                            selected = apiStyle == key,
                            onClick = { apiStyle = key },
                            label = { Text(stringResource(labelRes)) },
                        )
                    }
            }

            SettingsSwitchRow(
                title = stringResource(R.string.audio_allow_private),
                subtitle = stringResource(R.string.audio_allow_private_sub),
                checked = allowPrivate,
                onCheckedChange = { allowPrivate = it },
            )

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (cfg?.source == "saved" && !cfg.envExternalUrl.isNullOrBlank()) {
                    OutlinedButton(
                        onClick = { vm.saveAudioExternalConfig("", apiStyle, allowPrivate, resetToEnv = true) },
                        enabled = !s.audioBusy,
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(stringResource(R.string.audio_reset_env), maxLines = 1)
                    }
                }
                Button(
                    onClick = { vm.saveAudioExternalConfig(extUrl, apiStyle, allowPrivate) },
                    enabled = !s.audioBusy,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.weight(1f).testTag("audio_ext_save"),
                ) {
                    Text(stringResource(R.string.audio_save_test), maxLines = 1)
                }
            }
        }
    }
}

@Composable
private fun AudioStudioBottomSheet(
    s: UiState,
    vm: OmniViewModel,
    onDismiss: () -> Unit,
    onOpenSettings: () -> Unit,
) {
    val palette = LocalOmniPalette.current
    var mode by remember { mutableStateOf("music") }
    var prompt by remember { mutableStateOf("") }
    var duration by remember { mutableFloatStateOf(30f) }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = palette.surface,
    ) {
        Column(
            modifier =
                Modifier.fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            OmniSectionHeader(
                title = stringResource(R.string.studio_audio),
                icon = Icons.Default.GraphicEq,
                trailing = {
                    if (!s.localMode && s.connected) {
                        IconButton(
                            onClick = vm::refreshAudioStudio,
                            enabled = !s.audioBusy,
                            modifier = Modifier.size(34.dp),
                        ) {
                            Icon(Icons.Default.Refresh, stringResource(R.string.refresh), modifier = Modifier.size(18.dp))
                        }
                    }
                },
            )

            if (s.localMode || !s.connected) {
                Text(
                    stringResource(R.string.studio_remote_required),
                    style = MaterialTheme.typography.bodyMedium,
                    color = palette.textSecondary,
                )
                Button(
                    onClick = onOpenSettings,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) {
                    Text(stringResource(R.string.configure))
                }
            } else {
                val readyBackend =
                    s.audioCapabilities?.backends?.firstOrNull {
                        it.available && (it.supportedModes?.contains(mode) ?: true)
                    }
                if (readyBackend != null) {
                    val info =
                        listOfNotNull(
                                readyBackend.id,
                                readyBackend.activeDevice?.uppercase(),
                                readyBackend.memoryMode,
                            )
                            .joinToString(" · ")
                    StatusPill(
                        label = stringResource(R.string.audio_status_ready, info),
                        dotColor = palette.success,
                        backgroundColor = palette.successSoft,
                    )
                } else {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            stringResource(R.string.error_audio_unavailable),
                            style = MaterialTheme.typography.bodySmall,
                            color = palette.danger,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(onClick = onOpenSettings) {
                            Text(stringResource(R.string.configure))
                        }
                    }
                }

                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(
                            "tts" to R.string.audio_mode_tts,
                            "sfx" to R.string.audio_mode_sfx,
                            "music" to R.string.audio_mode_music,
                        )
                        .forEach { (key, res) ->
                            FilterChip(
                                selected = mode == key,
                                onClick = {
                                    mode = key
                                    duration = if (key == "music") 30f else 5f
                                },
                                label = { Text(stringResource(res)) },
                            )
                        }
                }

                OutlinedTextField(
                    value = prompt,
                    onValueChange = { prompt = it.take(4000) },
                    placeholder = { Text(stringResource(R.string.audio_prompt_hint)) },
                    minLines = 3,
                    maxLines = 6,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth(),
                )

                if (mode != "tts") {
                    Column {
                        Text(
                            stringResource(R.string.audio_duration_label, duration.toInt()),
                            style = MaterialTheme.typography.labelMedium.tabular(),
                            color = palette.textSecondary,
                        )
                        Slider(
                            value = duration,
                            onValueChange = { duration = it },
                            valueRange = if (mode == "music") 5f..180f else 1f..30f,
                        )
                    }
                }

                if (s.audioNotice == "queued") {
                    StatusPill(
                        label = stringResource(R.string.audio_job_queued_notice),
                        dotColor = palette.accent,
                        backgroundColor = palette.accentSoft,
                    )
                }

                Button(
                    onClick = {
                        vm.submitAudioGeneration(mode, prompt, duration.toDouble())
                        prompt = ""
                    },
                    enabled = !s.audioBusy && prompt.isNotBlank() && readyBackend != null,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) {
                    Text(stringResource(R.string.audio_generate))
                }

                HorizontalDivider(color = palette.border)
                Text(
                    stringResource(R.string.audio_recent_jobs),
                    style = MaterialTheme.typography.labelLarge,
                    color = palette.textSecondary,
                )
                if (s.audioJobs.isEmpty()) {
                    Text(
                        stringResource(R.string.audio_no_jobs),
                        style = MaterialTheme.typography.bodySmall,
                        color = palette.textMuted,
                    )
                } else {
                    s.audioJobs.take(5).forEach { job ->
                        Surface(
                            shape = RoundedCornerShape(12.dp),
                            color = palette.surfaceInput,
                            border = BorderStroke(1.dp, palette.border),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(
                                modifier = Modifier.padding(10.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Text(
                                    job.parameters.prompt.ifBlank { job.id },
                                    style = MaterialTheme.typography.bodySmall,
                                    color = palette.textPrimary,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                val statusLine =
                                    when {
                                        job.state == "failed" ->
                                            "${job.errorCode ?: "failed"}${job.errorDetail?.let { " · $it" } ?: ""}"
                                        job.state == "running" && job.progress <= 0.0 ->
                                            job.phaseDetail ?: stringResource(R.string.loading_model)
                                        job.state == "running" ->
                                            "${(job.progress * 100).toInt()}% · ${"%.0f".format(job.elapsedSeconds)}s"
                                        else -> job.state
                                    }
                                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    BadgeChip(text = job.mode.uppercase())
                                    BadgeChip(text = statusLine)
                                }
                            }
                        }
                    }
                }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}

@Composable
private fun RemoteStudioInfoSheet(
    studioKey: String,
    s: UiState,
    onDismiss: () -> Unit,
    onOpenSettings: () -> Unit,
) {
    val palette = LocalOmniPalette.current
    val uriHandler = LocalUriHandler.current
    val titleRes =
        when (studioKey) {
            "images" -> R.string.studio_images
            "videos" -> R.string.studio_video
            else -> R.string.studio_agents
        }
    val subRes =
        when (studioKey) {
            "images" -> R.string.studio_images_sub
            "videos" -> R.string.studio_video_sub
            else -> R.string.studio_agents_sub
        }

    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = palette.surface) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            OmniSectionHeader(title = stringResource(titleRes), icon = Icons.Default.AutoAwesome)
            Text(
                stringResource(subRes),
                style = MaterialTheme.typography.bodyMedium,
                color = palette.textSecondary,
            )
            if (s.localMode || !s.connected || s.url.isBlank()) {
                Text(
                    stringResource(R.string.studio_remote_required),
                    style = MaterialTheme.typography.bodySmall,
                    color = palette.textMuted,
                )
                Button(
                    onClick = onOpenSettings,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) {
                    Text(stringResource(R.string.configure))
                }
            } else {
                BadgeChip(text = s.url)
                Button(
                    onClick = {
                        runCatching { uriHandler.openUri(s.url) }
                        onDismiss()
                    },
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) {
                    Text(stringResource(R.string.studio_open_web))
                }
            }
            Spacer(Modifier.height(20.dp))
        }
    }
}

@Composable
private fun formatRelativeTime(isoTimestamp: String?): String? {
    if (isoTimestamp.isNullOrBlank()) return null
    val parsed = runCatching { Instant.parse(isoTimestamp) }.getOrNull() ?: return null
    val minutes = Duration.between(parsed, Instant.now()).toMinutes().coerceAtLeast(0)
    return when {
        minutes < 1 -> stringResource(R.string.time_just_now)
        minutes < 60 -> stringResource(R.string.time_minutes_ago, minutes.toInt())
        minutes < 60 * 24 -> stringResource(R.string.time_hours_ago, (minutes / 60).toInt())
        else -> stringResource(R.string.time_days_ago, (minutes / (60 * 24)).toInt())
    }
}

@Composable
private fun ConfirmDialog(text: Int, dismiss: () -> Unit, confirm: () -> Unit) {
    AlertDialog(
        onDismissRequest = dismiss,
        title = { Text(stringResource(R.string.confirm)) },
        text = { Text(stringResource(text)) },
        confirmButton = {
            TextButton(onClick = confirm) { Text(stringResource(R.string.confirm)) }
        },
        dismissButton = { TextButton(onClick = dismiss) { Text(stringResource(R.string.cancel)) } },
    )
}

private fun formatCtx(ctx: Int): String =
    if (ctx >= 1024 && ctx % 1024 == 0) "${ctx / 1024}K" else ctx.toString()

private fun size(bytes: Long): String =
    if (bytes >= 1024L * 1024 * 1024) "%.2f GiB".format(bytes / (1024.0 * 1024 * 1024))
    else "%.1f MiB".format(bytes / (1024.0 * 1024))
