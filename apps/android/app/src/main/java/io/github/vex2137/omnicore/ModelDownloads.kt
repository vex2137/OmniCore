package io.github.vex2137.omnicore

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CloudDownload
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.vex2137.omnicore.ui.theme.BadgeChip
import io.github.vex2137.omnicore.ui.theme.LocalOmniPalette
import io.github.vex2137.omnicore.ui.theme.OmniCard
import io.github.vex2137.omnicore.ui.theme.tabular

/** All weights, Range retries and checksum verification stay on the backend. */
@Composable
fun ModelDownloads(s: UiState, vm: OmniViewModel) {
    val palette = LocalOmniPalette.current
    var expanded by rememberSaveable { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    var confirmation by remember { mutableStateOf<RemoteFile?>(null) }

    OmniCard {
        Surface(
            onClick = { expanded = !expanded },
            color = palette.surfaceInput,
            shape = RoundedCornerShape(12.dp),
            border = BorderStroke(1.dp, palette.border),
            modifier = Modifier.fillMaxWidth().testTag("hub_toggle"),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Icon(
                    imageVector = Icons.Default.CloudDownload,
                    contentDescription = null,
                    tint = palette.accent,
                    modifier = Modifier.size(20.dp),
                )
                Text(
                    text = stringResource(R.string.huggingface),
                    style = MaterialTheme.typography.titleMedium,
                    color = palette.textPrimary,
                    modifier = Modifier.weight(1f),
                )
                Icon(
                    imageVector = if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                    contentDescription = null,
                    tint = palette.textSecondary,
                )
            }
        }

        AnimatedVisibility(visible = expanded) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(
                    stringResource(R.string.hub_hint),
                    style = MaterialTheme.typography.bodySmall,
                    color = palette.textSecondary,
                )
                OutlinedTextField(
                    query,
                    { query = it.take(256) },
                    label = { Text(stringResource(R.string.hub_query)) },
                    leadingIcon = { Icon(Icons.Default.Search, null, Modifier.size(18.dp)) },
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth().testTag("hub_query"),
                    singleLine = true,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Button(
                        onClick = { vm.searchHub(query) },
                        enabled = s.connected && !s.busy && query.isNotBlank(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f).testTag("hub_search"),
                    ) {
                        Text(stringResource(R.string.search))
                    }
                    OutlinedButton(
                        onClick = { vm.hubFiles(query) },
                        enabled = s.connected && !s.busy && query.contains('/'),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f).testTag("hub_files"),
                    ) {
                        Text(stringResource(R.string.list_files))
                    }
                }
                s.repositories.forEach { repository ->
                    Surface(
                        onClick = {
                            query = repository.id
                            vm.hubFiles(repository.id)
                        },
                        enabled = !s.busy,
                        shape = RoundedCornerShape(10.dp),
                        color = palette.surfaceInput,
                        border = BorderStroke(1.dp, palette.border),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            repository.id,
                            style = MaterialTheme.typography.bodyMedium,
                            color = palette.accent,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                        )
                    }
                }
                s.remoteFiles.forEach { file ->
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = palette.surfaceInput,
                        border = BorderStroke(1.dp, palette.border),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(
                            Modifier.padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text(
                                file.filename,
                                style = MaterialTheme.typography.titleSmall,
                                color = palette.textPrimary,
                            )
                            Text(
                                "${formatDownloadBytes(file.sizeBytes)} · ${file.license ?: stringResource(R.string.unknown)}",
                                style = MaterialTheme.typography.bodySmall.tabular(),
                                color = palette.textSecondary,
                            )
                            OutlinedButton(
                                onClick = { confirmation = file },
                                enabled = !s.busy && s.connected,
                                shape = RoundedCornerShape(10.dp),
                                modifier = Modifier.testTag("download_file"),
                            ) {
                                Text(stringResource(R.string.download))
                            }
                        }
                    }
                }
            }
        }

        if (s.downloads.isNotEmpty()) {
            HorizontalDivider(color = palette.border)
            Text(
                stringResource(R.string.downloads),
                style = MaterialTheme.typography.titleSmall,
                color = palette.textSecondary,
            )
        }
        s.downloads.forEach { record ->
            Surface(
                shape = RoundedCornerShape(12.dp),
                color = palette.surfaceInput,
                border = BorderStroke(1.dp, palette.border),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(
                    Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            record.source.filename,
                            style = MaterialTheme.typography.titleSmall,
                            color = palette.textPrimary,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        val badgeColor =
                            when (record.state) {
                                "completed" -> palette.success
                                "running", "queued" -> palette.accent
                                "cancelled" -> palette.warning
                                else -> palette.danger
                            }
                        BadgeChip(
                            text = stringResource(downloadStatus(record.state)),
                            containerColor = badgeColor.copy(alpha = 0.16f),
                            contentColor = badgeColor,
                            borderColor = badgeColor.copy(alpha = 0.35f),
                        )
                    }
                    Text(
                        "${formatDownloadBytes(record.receivedBytes)} / ${formatDownloadBytes(record.source.sizeBytes)} (${record.percent.toInt()}%)",
                        style = MaterialTheme.typography.labelSmall.tabular(),
                        color = palette.textSecondary,
                    )
                    LinearProgressIndicator(
                        progress = { (record.percent / 100).toFloat().coerceIn(0f, 1f) },
                        modifier = Modifier.fillMaxWidth().height(6.dp),
                        trackColor = palette.border,
                    )
                    record.errorCode?.let {
                        Text(
                            stringResource(R.string.error_generic, it),
                            style = MaterialTheme.typography.bodySmall,
                            color = palette.danger,
                        )
                    }
                    when (record.state) {
                        "queued",
                        "running" ->
                            TextButton(
                                onClick = { vm.cancelDownload(record.id) },
                                enabled = !s.busy && s.connected,
                                modifier = Modifier.testTag("download_cancel"),
                            ) {
                                Text(stringResource(R.string.cancel_download))
                            }
                        "failed",
                        "interrupted",
                        "cancelled" ->
                            TextButton(
                                onClick = { vm.resumeDownload(record.id) },
                                enabled = !s.busy && s.connected,
                                modifier = Modifier.testTag("download_resume"),
                            ) {
                                Text(stringResource(R.string.resume_download))
                            }
                        "completed" -> {
                            Text(
                                stringResource(
                                    if (record.integrityVerified) R.string.integrity_verified
                                    else R.string.integrity_unavailable
                                ),
                                style = MaterialTheme.typography.bodySmall,
                                color = if (record.integrityVerified) palette.success else palette.textSecondary,
                            )
                            record.path?.let { path ->
                                FilledTonalButton(
                                    onClick = { vm.importModel(path) },
                                    enabled = !s.busy && !s.generating && s.connected,
                                    shape = RoundedCornerShape(10.dp),
                                    modifier = Modifier.testTag("download_import"),
                                ) {
                                    Text(stringResource(R.string.import_download))
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    confirmation?.let { file ->
        AlertDialog(
            onDismissRequest = { confirmation = null },
            title = { Text(stringResource(R.string.confirm_download)) },
            text = {
                Text(
                    stringResource(
                        R.string.download_consent,
                        file.repository,
                        file.filename,
                        file.sizeBytes,
                        file.license ?: stringResource(R.string.unknown),
                    )
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        vm.download(file)
                        confirmation = null
                    },
                    modifier = Modifier.testTag("download_confirm"),
                ) {
                    Text(stringResource(R.string.confirm))
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmation = null }) {
                    Text(stringResource(R.string.cancel))
                }
            },
        )
    }
}

private fun downloadStatus(state: String) =
    when (state) {
        "queued" -> R.string.queued
        "running" -> R.string.downloading
        "completed" -> R.string.completed
        "cancelled" -> R.string.cancelled
        "interrupted" -> R.string.interrupted
        else -> R.string.failed
    }

internal fun formatDownloadBytes(bytes: Long): String =
    when {
        bytes >= 1024L * 1024 * 1024 -> "%.2f GB".format(bytes / (1024.0 * 1024 * 1024))
        bytes >= 1024L * 1024 -> "%.1f MB".format(bytes / (1024.0 * 1024))
        bytes >= 1024L -> "%.1f KB".format(bytes / 1024.0)
        else -> "$bytes B"
    }
