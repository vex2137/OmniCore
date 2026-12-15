package io.github.vex2137.omnicore

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import io.github.vex2137.omnicore.ui.theme.BadgeChip
import io.github.vex2137.omnicore.ui.theme.LocalOmniPalette
import io.github.vex2137.omnicore.ui.theme.OmniCard
import io.github.vex2137.omnicore.ui.theme.OmniSectionHeader
import io.github.vex2137.omnicore.ui.theme.tabular
import kotlin.math.roundToInt

@Composable
fun GenerationSettings(s: UiState, vm: OmniViewModel, onSaved: (() -> Unit)? = null) {
    val palette = LocalOmniPalette.current
    var temperature by
        rememberSaveable(s.parameters) { mutableStateOf(s.parameters.temperature.toString()) }
    var topP by rememberSaveable(s.parameters) { mutableStateOf(s.parameters.topP.toString()) }
    var tokens by
        rememberSaveable(s.parameters) {
            mutableStateOf(s.parameters.maxTokens?.takeIf { it > 0 }?.toString().orEmpty())
        }
    var context by
        rememberSaveable(s.parameters) { mutableStateOf(s.parameters.context.toString()) }
    var device by rememberSaveable(s.parameters) { mutableStateOf(s.parameters.device) }
    var gpuLayersText by
        rememberSaveable(s.parameters) {
            mutableStateOf(
                if (s.parameters.device == "cpu") "0"
                else (s.parameters.gpuLayers.takeIf { it > 0 } ?: 99).toString()
            )
        }
    var kvCache by rememberSaveable(s.parameters) { mutableStateOf(s.parameters.cacheTypeK) }
    val llama = s.models.firstOrNull { it.id == s.selectedModel }?.backend != "ollama"
    var thinking by rememberSaveable(s.parameters) { mutableStateOf(s.parameters.thinking) }
    var prompt by rememberSaveable(s.parameters) { mutableStateOf(s.parameters.systemPrompt) }

    val parsedLayers = gpuLayersText.toIntOrNull()?.coerceIn(0, 999) ?: 0
    val trimmedTokens = tokens.trim()
    val parsedMaxTokens =
        when {
            trimmedTokens.isEmpty() -> null
            else -> trimmedTokens.toIntOrNull() ?: 0
        }
    val parameters =
        s.parameters.copy(
            temperature = temperature.toDoubleOrNull() ?: Double.NaN,
            topP = topP.toDoubleOrNull() ?: Double.NaN,
            maxTokens = parsedMaxTokens,
            context = context.toIntOrNull() ?: 0,
            systemPrompt = prompt,
            thinking = thinking,
            device = if (llama) device else s.parameters.device,
            gpuLayers =
                if (!llama) s.parameters.gpuLayers
                else if (device == "cpu") 0 else parsedLayers.takeIf { it > 0 } ?: 99,
            gpuOffloadMode =
                if (!llama) s.parameters.gpuOffloadMode
                else when (device) {
                    "cpu" -> "cpu"
                    "auto" -> "auto"
                    else -> if (parsedLayers >= 99) "max" else "manual"
                },
            cacheTypeK = if (llama) kvCache else s.parameters.cacheTypeK,
            cacheTypeV = if (llama) kvCache else s.parameters.cacheTypeV,
        )

    OmniCard {
        OmniSectionHeader(title = stringResource(R.string.generation), icon = Icons.Default.Tune)
        Text(
            stringResource(
                if (s.selectedConversation != null) R.string.parameters_conversation
                else R.string.parameters_defaults
            ),
            style = MaterialTheme.typography.bodySmall,
            color = palette.textSecondary,
        )

        if (llama) {
            Text(
                stringResource(R.string.processing_backend),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                val gpuKey = if (s.localMode) "vulkan" else "cuda"
                val gpuLabel = if (s.localMode) R.string.mode_vulkan else R.string.mode_cuda
                listOf(
                        "auto" to R.string.mode_auto,
                        "cpu" to R.string.mode_cpu,
                        gpuKey to gpuLabel,
                    )
                    .forEach { (mode, label) ->
                        FilterChip(
                            selected =
                                device == mode ||
                                    (mode == "cuda" && device.startsWith("CUDA")) ||
                                    (mode == "vulkan" && device.startsWith("Vulkan")),
                            onClick = {
                                device = mode
                                if (mode == "cpu") gpuLayersText = "0"
                                else if ((gpuLayersText.toIntOrNull() ?: 0) <= 0) gpuLayersText = "99"
                            },
                            label = { Text(stringResource(label)) },
                        )
                    }
            }
            if (device != "cpu") {
                OutlinedTextField(
                    gpuLayersText,
                    { gpuLayersText = it.filter(Char::isDigit).take(4) },
                    label = { Text(stringResource(R.string.gpu_layers_setting)) },
                    singleLine = true,
                    shape = RoundedCornerShape(12.dp),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth().testTag("parameter_gpu_layers"),
                )
            }
            Text(
                stringResource(R.string.kv_cache),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("f16", "q8_0", "q4_0").forEach { mode ->
                    FilterChip(
                        selected = kvCache == mode,
                        onClick = { kvCache = mode },
                        label = {
                            Text(
                                mode.uppercase(),
                                style = MaterialTheme.typography.labelMedium.tabular(),
                            )
                        },
                    )
                }
            }
        }

        HorizontalDivider(color = palette.border)

        val tempFloat = (temperature.toFloatOrNull() ?: 0.7f).coerceIn(0f, 2f)
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    stringResource(R.string.temperature),
                    style = MaterialTheme.typography.labelLarge,
                    color = palette.textPrimary,
                )
                BadgeChip(
                    text = "%.2f".format(tempFloat),
                    containerColor = palette.accentSoft,
                    contentColor = palette.accent,
                    borderColor = palette.accent.copy(alpha = 0.35f),
                )
            }
            Slider(
                value = tempFloat,
                onValueChange = { raw ->
                    val snapped = (raw * 20f).roundToInt() / 20f
                    temperature = "%.2f".format(java.util.Locale.US, snapped)
                },
                valueRange = 0f..2f,
                steps = 39,
                modifier = Modifier.testTag("parameter_${R.string.temperature}"),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("0.20" to "0.2", "0.70" to "0.7", "1.00" to "1.0").forEach { (valStr, label) ->
                    FilterChip(
                        selected = kotlin.math.abs(tempFloat - valStr.toFloat()) < 0.025f,
                        onClick = { temperature = valStr },
                        label = { Text(label, style = MaterialTheme.typography.labelMedium.tabular()) },
                    )
                }
            }
        }

        OutlinedTextField(
            topP,
            { topP = it.take(16) },
            label = { Text(stringResource(R.string.top_p)) },
            singleLine = true,
            shape = RoundedCornerShape(12.dp),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
            modifier = Modifier.fillMaxWidth().testTag("parameter_${R.string.top_p}"),
        )

        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    stringResource(R.string.max_tokens),
                    style = MaterialTheme.typography.labelLarge,
                    color = palette.textPrimary,
                )
                FilterChip(
                    selected = tokens.isBlank(),
                    onClick = { tokens = if (tokens.isBlank()) "1024" else "" },
                    label = { Text(stringResource(R.string.model_max_chip)) },
                )
            }
            OutlinedTextField(
                tokens,
                { tokens = it.filter(Char::isDigit).take(8) },
                placeholder = { Text(stringResource(R.string.max_tokens_unlimited)) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth().testTag("parameter_${R.string.max_tokens}"),
            )
        }

        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                stringResource(R.string.context),
                style = MaterialTheme.typography.labelLarge,
                color = palette.textPrimary,
            )
            Row(
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf(2048 to "2K", 4096 to "4K", 8192 to "8K", 16384 to "16K", 32768 to "32K")
                    .forEach { (value, label) ->
                        FilterChip(
                            selected = context.toIntOrNull() == value,
                            onClick = { context = value.toString() },
                            label = {
                                Text(label, style = MaterialTheme.typography.labelMedium.tabular())
                            },
                        )
                    }
            }
            OutlinedTextField(
                context,
                { context = it.filter(Char::isDigit).take(8) },
                placeholder = { Text(stringResource(R.string.context_custom_hint)) },
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth().testTag("parameter_${R.string.context}"),
            )
        }

        OutlinedTextField(
            prompt,
            { prompt = it.take(16384) },
            label = { Text(stringResource(R.string.system_prompt)) },
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier.fillMaxWidth(),
            minLines = 2,
            maxLines = 5,
        )

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                stringResource(R.string.thinking),
                style = MaterialTheme.typography.bodyMedium,
                color = palette.textPrimary,
                modifier = Modifier.weight(1f).padding(end = 12.dp),
            )
            Switch(checked = thinking, onCheckedChange = { thinking = it })
        }

        if (!parameters.valid()) {
            Text(
                stringResource(R.string.error_parameters),
                style = MaterialTheme.typography.bodySmall,
                color = palette.danger,
            )
        }

        Button(
            onClick = {
                vm.parameters(parameters)
                onSaved?.invoke()
            },
            enabled =
                parameters.valid() &&
                    !s.busy &&
                    !s.generating &&
                    (s.connected || s.selectedConversation == null),
            shape = RoundedCornerShape(14.dp),
            modifier = Modifier.fillMaxWidth().height(48.dp).testTag("parameters_save"),
        ) {
            Text(stringResource(R.string.save_parameters))
        }
    }
}
