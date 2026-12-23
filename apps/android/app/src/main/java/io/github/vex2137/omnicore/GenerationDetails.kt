@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package io.github.vex2137.omnicore

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.Cancel
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Memory
import androidx.compose.material.icons.filled.Schedule
import androidx.compose.material.icons.filled.Speed
import androidx.compose.material.icons.filled.Tag
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import io.github.vex2137.omnicore.ui.theme.LocalOmniPalette
import io.github.vex2137.omnicore.ui.theme.tabular
import kotlin.math.abs

internal enum class CompactMetricKind {
    CANCELLED,
    TTFT,
    TOKENS,
    SPEED,
    DURATION,
    DEVICE,
}

internal data class CompactMetric(val kind: CompactMetricKind, val text: String)

internal data class StatEntry(val label: String, val value: String)

internal data class StatLabels(
    val firstAnswer: String,
    val modelLoadTime: String,
    val context: String,
    val finishReason: String,
    val completed: String,
    val finishLength: String,
    val cancelled: String,
    val failed: String,
    val offloadedLayers: String,
    val device: String,
    val cpuFallback: String,
    val gpuUnavailable: String = "GPU unavailable",
    val gpuError: String = "GPU error",
)

private fun formatShortSeconds(seconds: Double): String =
    if (seconds >= 10.0) "%.1fs".format(seconds) else "%.2fs".format(seconds)

internal fun buildCompactMetrics(
    s: GenerationStatistics,
    cancelledLabel: String,
): List<CompactMetric> {
    val items = mutableListOf<CompactMetric>()
    if (s.finishReason == "cancelled") {
        items.add(CompactMetric(CompactMetricKind.CANCELLED, cancelledLabel))
    }
    val ttft = s.ttftSeconds ?: s.firstAnswerSeconds
    if (ttft != null) {
        items.add(CompactMetric(CompactMetricKind.TTFT, formatShortSeconds(ttft)))
    }
    val output = s.outputTokens?.let { if (s.outputTokensSource == "estimate") "~$it" else "$it" }
    when {
        s.inputTokens != null && output != null ->
            items.add(CompactMetric(CompactMetricKind.TOKENS, "${s.inputTokens}→$output"))
        output != null ->
            items.add(CompactMetric(CompactMetricKind.TOKENS, "$output tok"))
        s.inputTokens != null ->
            items.add(CompactMetric(CompactMetricKind.TOKENS, "${s.inputTokens} in"))
    }
    s.tokensPerSecond?.let {
        items.add(CompactMetric(CompactMetricKind.SPEED, "%.1f tok/s".format(it)))
    }
    s.generationSeconds?.let {
        items.add(CompactMetric(CompactMetricKind.DURATION, formatShortSeconds(it)))
    }
    if (items.isEmpty()) {
        s.executionDevice?.let { items.add(CompactMetric(CompactMetricKind.DEVICE, it)) }
    }
    return items
}

internal fun formatCompactMetrics(
    s: GenerationStatistics,
    cancelledLabel: String,
): List<String> = buildCompactMetrics(s, cancelledLabel).map { it.text }

private fun formatFallbackDetail(reason: String, labels: StatLabels): String {
    val norm = reason.trim().lowercase()
    return when {
        norm.isEmpty() -> labels.gpuUnavailable
        "gpu-inference-failed" in norm || "error" in norm || "failed" in norm -> labels.gpuError
        "no-compatible-gpu" in norm ||
            "vulkan" in norm ||
            "unavailable" in norm ||
            "unsupported" in norm ||
            "no-gpu" in norm -> labels.gpuUnavailable
        else -> reason.trim()
    }
}

internal fun buildStatEntries(s: GenerationStatistics, labels: StatLabels): List<StatEntry> {
    val rows = mutableListOf<StatEntry>()

    // Only show First answer separately if reasoning/thinking delayed it noticeably past TTFT.
    if (
        s.firstAnswerSeconds != null &&
            s.ttftSeconds != null &&
            abs(s.firstAnswerSeconds - s.ttftSeconds) >= 0.05
    ) {
        rows.add(StatEntry(labels.firstAnswer, "%.2f s".format(s.firstAnswerSeconds)))
    }

    if (s.modelLoadSeconds != null && s.modelLoadSeconds > 0.0) {
        rows.add(StatEntry(labels.modelLoadTime, "%.2f s".format(s.modelLoadSeconds)))
    }

    if (s.contextUsedTokens != null && s.contextLimitTokens != null) {
        val ctxText =
            if (s.contextLimitTokens > 0) {
                val pct =
                    ((s.contextUsedTokens * 100.0) / s.contextLimitTokens).toInt().coerceIn(0, 100)
                "${s.contextUsedTokens}/${s.contextLimitTokens} ($pct%)"
            } else {
                "${s.contextUsedTokens}/${s.contextLimitTokens}"
            }
        rows.add(StatEntry(labels.context, ctxText))
    }

    s.finishReason?.let { reason ->
        val display =
            when (reason) {
                "stop" -> labels.completed
                "length" -> labels.finishLength
                "cancelled" -> labels.cancelled
                "error" -> labels.failed
                else -> reason
            }
        rows.add(StatEntry(labels.finishReason, display))
    }

    if (s.gpuOffloadedLayers != null && s.gpuOffloadedLayers > 0) {
        rows.add(StatEntry(labels.offloadedLayers, s.gpuOffloadedLayers.toString()))
    }

    // Merge executionDevice + fallbackReason into a single clear Device row (never duplicate).
    val deviceText =
        when {
            s.executionDevice != null && !s.fallbackReason.isNullOrBlank() ->
                "${s.executionDevice} (fallback: ${formatFallbackDetail(s.fallbackReason, labels)})"
            s.executionDevice != null -> s.executionDevice
            !s.fallbackReason.isNullOrBlank() -> labels.cpuFallback
            else -> null
        }
    if (deviceText != null) {
        rows.add(StatEntry(labels.device, deviceText))
    }

    return rows
}

@Composable
fun GenerationDetails(s: GenerationStatistics, isStreaming: Boolean = false) {
    if (isStreaming) return

    val cancelledLabel = stringResource(R.string.cancelled)
    val labels =
        StatLabels(
            firstAnswer = stringResource(R.string.first_answer),
            modelLoadTime = stringResource(R.string.model_load_time),
            context = stringResource(R.string.context),
            finishReason = stringResource(R.string.finish_reason),
            completed = stringResource(R.string.completed),
            finishLength = stringResource(R.string.finish_length),
            cancelled = cancelledLabel,
            failed = stringResource(R.string.failed),
            offloadedLayers = stringResource(R.string.offloaded_layers),
            device = stringResource(R.string.device),
            cpuFallback = stringResource(R.string.cpu_fallback),
            gpuUnavailable = stringResource(R.string.fallback_gpu_unavailable),
            gpuError = stringResource(R.string.fallback_gpu_error),
        )
    val compactItems = buildCompactMetrics(s, cancelledLabel)
    val entries = buildStatEntries(s, labels)
    if (compactItems.isEmpty() && entries.isEmpty()) return

    var expanded by rememberSaveable { mutableStateOf(false) }
    val detailsLabel = stringResource(R.string.stats_details)
    val hideLabel = stringResource(R.string.stats_hide_details)
    val palette = LocalOmniPalette.current

    Column(Modifier.fillMaxWidth().padding(top = 6.dp)) {
        HorizontalDivider(color = palette.border.copy(alpha = 0.55f), thickness = 0.5.dp)
        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            FlowRow(
                modifier = Modifier.weight(1f).testTag("stats_compact"),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                compactItems.forEach { item ->
                    val icon =
                        when (item.kind) {
                            CompactMetricKind.CANCELLED -> Icons.Default.Cancel
                            CompactMetricKind.TTFT -> Icons.Default.Bolt
                            CompactMetricKind.TOKENS -> Icons.Default.Tag
                            CompactMetricKind.SPEED -> Icons.Default.Speed
                            CompactMetricKind.DURATION -> Icons.Default.Schedule
                            CompactMetricKind.DEVICE -> Icons.Default.Memory
                        }
                    val tint =
                        when (item.kind) {
                            CompactMetricKind.CANCELLED -> palette.warning
                            CompactMetricKind.SPEED -> palette.accent
                            else -> palette.textMuted
                        }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Icon(
                            imageVector = icon,
                            contentDescription = null,
                            tint = tint,
                            modifier = Modifier.size(12.dp),
                        )
                        Text(
                            text = item.text,
                            style = MaterialTheme.typography.labelSmall.tabular(),
                            color =
                                if (item.kind == CompactMetricKind.CANCELLED) palette.warning
                                else palette.textMuted,
                            maxLines = 1,
                        )
                    }
                }
            }
            if (entries.isNotEmpty()) {
                TextButton(
                    onClick = { expanded = !expanded },
                    contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp),
                    modifier =
                        Modifier.height(26.dp).testTag("stats_toggle").semantics {
                            stateDescription = if (expanded) hideLabel else detailsLabel
                        },
                ) {
                    Text(
                        text = if (expanded) hideLabel else detailsLabel,
                        style = MaterialTheme.typography.labelSmall,
                        color = palette.textSecondary,
                    )
                    Spacer(Modifier.width(2.dp))
                    Icon(
                        imageVector =
                            if (expanded) Icons.Default.KeyboardArrowUp
                            else Icons.Default.KeyboardArrowDown,
                        contentDescription = null,
                        tint = palette.textSecondary,
                        modifier = Modifier.size(14.dp),
                    )
                }
            }
        }
        AnimatedVisibility(visible = expanded && entries.isNotEmpty()) {
            Surface(
                shape = RoundedCornerShape(12.dp),
                color = palette.surfaceInput,
                border = BorderStroke(1.dp, palette.border),
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp).testTag("stats_expanded_panel"),
            ) {
                Column(
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    entries.forEach { entry ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                            verticalAlignment = Alignment.Top,
                        ) {
                            Text(
                                text = entry.label,
                                style = MaterialTheme.typography.labelSmall,
                                color = palette.textMuted,
                                modifier = Modifier.weight(1f),
                            )
                            Text(
                                text = entry.value,
                                style = MaterialTheme.typography.labelSmall.tabular(),
                                color = palette.textPrimary,
                                fontWeight = FontWeight.Medium,
                            )
                        }
                    }
                }
            }
        }
    }
}
