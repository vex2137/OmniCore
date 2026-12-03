/**
 * OmniCore v1.1.0 Responsive Desktop & Mobile Web UI Controller
 * - Zero-framework, XSS-safe DOM updates
 * - rAF-batched token streaming (no layout thrashing or full-list re-renders)
 * - Full v1.0.0 parity (Chat, Models, HF, Agents, Hardware/CUDA, Settings) + v1.1.0 Image Studio
 */

import { OmniClient } from "./api.js";
import { I18n } from "./i18n.js";

const $ = (id) => document.getElementById(id);
const i18n = new I18n();

const LOCAL_PREFS_KEY = "omnicore.user_settings";
const SHORTCUTS_KEY = "omnicore.shortcuts";
const DISMISSED_DL_KEY = "omnicore.dismissed_downloads";
const RUNTIME_STORAGE_KEY = "omnicore.model_runtime";

const SYSTEM_PROMPT_PRESETS = {
  default: "",
  concise: "Be clear, direct, and concise. Avoid unnecessary filler.",
  dev: "You are a senior software engineer. Give accurate, idiomatic, production-ready answers.",
  pl: "Jesteś pomocnym asystentem AI. Odpowiadaj naturalnie, zwięźle i precyzyjnie po polsku.",
  reviewer:
    "Act as a rigorous technical reviewer. Challenge weak assumptions, identify edge cases, security risks, and concrete improvements.",
};

const DEFAULT_LOCAL_PREFS = {
  autoTitle: true,
  density: "comfortable",
  notifyComplete: true,
  llmTemp: 0.7,
  llmMaxTokens: 1024,
  llmPreset: "default",
  llmSystemPrompt: "",
  imgDefaultSteps: 20,
  imgDefaultCfg: 7.0,
};

const DEFAULT_SHORTCUTS = {
  new_chat: "Ctrl+K",
  focus_chat: "Alt+C",
  stop_gen: "Ctrl+Shift+X",
  toggle_sidebar: "Ctrl+B",
  view_chat: "Alt+1",
  view_images: "Alt+2",
  view_models: "Alt+3",
  view_agents: "Alt+4",
  view_hardware: "Alt+5",
  view_settings: "Alt+6",
  generate_image: "Ctrl+Enter",
  free_vram: "Alt+V",
  toggle_theme: "Alt+T",
  open_help: "Ctrl+/",
};

const SHORTCUT_META = [
  { id: "new_chat", labelKey: "settings.shortcut_new_chat" },
  { id: "focus_chat", labelKey: "settings.shortcut_focus_chat" },
  { id: "stop_gen", labelKey: "settings.shortcut_stop_gen" },
  { id: "toggle_sidebar", labelKey: "settings.shortcut_sidebar" },
  { id: "view_chat", labelKey: "settings.shortcut_view_chat" },
  { id: "view_images", labelKey: "settings.shortcut_view_images" },
  { id: "view_models", labelKey: "settings.shortcut_view_models" },
  { id: "view_agents", labelKey: "settings.shortcut_view_agents" },
  { id: "view_hardware", labelKey: "settings.shortcut_view_hardware" },
  { id: "view_settings", labelKey: "settings.shortcut_view_settings" },
  { id: "generate_image", labelKey: "settings.shortcut_generate" },
  { id: "free_vram", labelKey: "settings.shortcut_free_vram" },
  { id: "toggle_theme", labelKey: "settings.shortcut_toggle_theme" },
  { id: "open_help", labelKey: "settings.shortcut_open_help" },
];

function loadJsonStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? { ...fallback, ...JSON.parse(raw) } : { ...fallback };
  } catch {
    return { ...fallback };
  }
}

function saveJsonStorage(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota/restriction errors
  }
}

function loadDismissedDownloads() {
  try {
    const raw = localStorage.getItem(DISMISSED_DL_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(arr) ? arr : []);
  } catch {
    return new Set();
  }
}

function saveDismissedDownloads(set) {
  try {
    localStorage.setItem(DISMISSED_DL_KEY, JSON.stringify([...set].slice(-200)));
  } catch {
    // Ignore
  }
}

function loadRuntimeStore() {
  try {
    const raw = localStorage.getItem(RUNTIME_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    if (parsed && typeof parsed === "object") {
      return {
        global: parsed.global && typeof parsed.global === "object" ? parsed.global : {},
        models: parsed.models && typeof parsed.models === "object" ? parsed.models : {},
      };
    }
  } catch {
    // Ignore storage errors
  }
  return { global: {}, models: {} };
}

function saveRuntimeForModel(modelId, runtime) {
  const store = loadRuntimeStore();
  store.global = { ...runtime };
  if (modelId) {
    store.models[modelId] = { ...runtime };
  }
  saveJsonStorage(RUNTIME_STORAGE_KEY, store);
}

const state = {
  view: "chat",
  preferences: { locale: "en-US", theme: "dark", mode: "simple" },
  localPrefs: loadJsonStorage(LOCAL_PREFS_KEY, DEFAULT_LOCAL_PREFS),
  shortcuts: loadJsonStorage(SHORTCUTS_KEY, DEFAULT_SHORTCUTS),
  recordingShortcutId: null,
  dismissedDownloads: loadDismissedDownloads(),
  hfRepos: [],
  hfFilesCache: new Map(),
  chatRuntime: {
    gpu_offload_mode: "auto",
    gpu_layers: 32,
    context_size: 4096,
    cache_type_k: "f16",
    cache_type_v: "f16",
    temperature: 0.7,
    max_tokens: 1024,
    max_tokens_auto: false,
  },
  chatSystemPromptOverride: null,
  folderPickerCurrent: "",
  folderPickerParent: null,
  folderPickerHome: "",
  folderPickerOnSelect: null,
  conversations: [],
  activeConvId: null,
  textModels: [],
  imageModels: [],
  imageDirectories: { directories: [], default_directory: "", removable: [] },
  imageEngine: null,
  gallery: [],
  vram: null,
  diagnostics: null,
  textEngines: [],
  activeTextJobId: null,
  activeAgentRunId: null,
  activeAgentPollTimer: 0,
  activeImageJobId: null,
  imgSamplingStartedAt: null,
  imgSamplingStartStep: 0,
  activeImageStreamAbort: null,
  activeTextStreamAbort: null,
  lightboxImage: null,
  wsHandle: null,
  // rAF streaming buffer for active assistant message
  streamNode: null,
  streamPending: null,
  streamRaf: 0,
};

const api = new OmniClient({
  onUnauthorized: () => {
    $("auth-modal").hidden = false;
    $("auth-modal-input").focus();
  },
});

/* ---------- Utilities ---------- */

function formatBytes(bytes) {
  if (bytes == null || Number.isNaN(bytes)) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = Math.max(0, Number(bytes));
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(idx >= 2 ? 2 : 0)} ${units[idx]}`;
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child == null) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function toast(message, kind = "info") {
  const box = $("toast-container");
  const item = el("div", { class: `toast toast-${kind}`, text: message });
  box.append(item);
  setTimeout(() => item.remove(), 4200);
}

function applyTheme(theme) {
  const resolved =
    theme === "system"
      ? window.matchMedia("(prefers-color-scheme: light)").matches
        ? "light"
        : "dark"
      : theme || "dark";
  document.documentElement.setAttribute("data-theme", resolved);
}

function formatDurationShort(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}m ${rem}s`;
}

function playCompletionChime() {
  if (!state.localPrefs.notifyComplete) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(660, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.12);
    gain.gain.setValueAtTime(0.05, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.22);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.24);
    setTimeout(() => ctx.close(), 350);
  } catch {
    // Ignore audio context autoplay restrictions
  }
}

function generateAutoTitle(prompt) {
  let clean = String(prompt || "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/[`*_#>\[\]()]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const filler = /^(?:cześć|hej|siema|witam|proszę|prosze|hi|hello|hey|please|can you|could you)\b[,!.:;\s-]*/i;
  const stripped = clean.replace(filler, "").trim();
  if (stripped.split(/\s+/).length >= 2) clean = stripped;
  const words = clean.split(/\s+/).filter(Boolean).slice(0, 6);
  let title = words.join(" ").replace(/[.,;:!?-]+$/, "").trim();
  if (title.length > 48) title = `${title.slice(0, 45).trimEnd()}…`;
  if (!title) return "";
  return title[0].toUpperCase() + title.slice(1);
}

function isDefaultChatTitle(title) {
  const t = String(title || "").trim().toLowerCase();
  return !t || t === "new chat" || t === "nowy czat" || t === "untitled" || t === "nowa rozmowa";
}

function parseQuantization(filename) {
  const name = String(filename || "");
  const match = name.match(/(?:^|[._-])((?:I?Q[1-8](?:_[01KM](?:_[SML]|_XS|_XXS)?)?)|(?:B?F16)|(?:F32))(?:[._-]|$)/i);
  return match ? match[1].toUpperCase() : "GGUF";
}

function detectedGpuVramBytes() {
  const primary = state.vram?.nvidia_devices?.[0];
  if (primary?.total_bytes > 0) return Number(primary.total_bytes);
  const diagGpu = state.diagnostics?.hardware?.gpus?.[0];
  if (diagGpu?.vram_total_bytes > 0) return Number(diagGpu.vram_total_bytes);
  if (diagGpu?.total_bytes > 0) return Number(diagGpu.total_bytes);
  return 0;
}

function gpuTotalVramBytes() {
  return detectedGpuVramBytes() || 8 * 1024 ** 3;
}

function getModelMaxContext(model) {
  const meta = model?.metadata || {};
  const layoutCtx = Number(meta.layout?.context_length);
  if (Number.isFinite(layoutCtx) && layoutCtx >= 2048) {
    return Math.min(1048576, Math.round(layoutCtx));
  }
  const ggufMeta = meta.metadata || {};
  const arch = meta.architecture || ggufMeta["general.architecture"];
  if (arch) {
    const direct = Number(ggufMeta[`${arch}.context_length`]);
    if (Number.isFinite(direct) && direct >= 2048) {
      return Math.min(1048576, Math.round(direct));
    }
  }
  for (const [k, v] of Object.entries(ggufMeta)) {
    if (k.endsWith(".context_length")) {
      const n = Number(v);
      if (Number.isFinite(n) && n >= 2048) return Math.min(1048576, Math.round(n));
    }
  }
  const top = Number(meta.context_length);
  if (Number.isFinite(top) && top >= 2048) return Math.min(1048576, Math.round(top));
  return 32768;
}

function getModelMaxLayers(model) {
  const meta = model?.metadata || {};
  const layoutBlocks = Number(meta.layout?.block_count);
  if (Number.isFinite(layoutBlocks) && layoutBlocks > 0) {
    return Math.min(128, Math.max(1, Math.round(layoutBlocks)));
  }
  const ggufMeta = meta.metadata || {};
  for (const [k, v] of Object.entries(ggufMeta)) {
    if ((k.endsWith(".block_count") || k.endsWith(".n_layer")) && Number(v) > 0) {
      return Math.min(128, Math.max(1, Math.round(Number(v))));
    }
  }
  if (Number(meta.block_count) > 0) return Math.min(128, Math.round(Number(meta.block_count)));
  if (Number(meta.layer_count) > 0) return Math.min(128, Math.round(Number(meta.layer_count)));
  const sizeGb = (Number(model?.size_bytes) || 0) / 1024 ** 3;
  if (sizeGb <= 0.05) return 32;
  if (sizeGb <= 2.2) return 24;
  if (sizeGb <= 5.5) return 32;
  if (sizeGb <= 10) return 40;
  if (sizeGb <= 18) return 48;
  return 64;
}

function parseGgufKvLayout(model, maxLayers) {
  const meta = model?.metadata || {};
  const layout = meta.layout || {};
  const ggufMeta = meta.metadata || {};
  const arch = String(
    layout.architecture || meta.architecture || ggufMeta["general.architecture"] || ""
  ).toLowerCase();

  let kvAttentionLayers =
    typeof layout.kv_attention_layers === "number" ? layout.kv_attention_layers : null;
  let headCountKv = typeof layout.head_count_kv === "number" ? layout.head_count_kv : null;
  let fullAttnInterval =
    typeof layout.full_attention_interval === "number" ? layout.full_attention_interval : null;
  let keyLength = Number(layout.key_length) || 0;
  let valueLength = Number(layout.value_length) || 0;
  let slidingWindow = Number(layout.sliding_window) || 0;
  let hasShortconv = layout.shortconv_l_cache != null;
  let headCount = 0;
  let embLen = Number(layout.embedding_length) || 0;

  for (const [k, v] of Object.entries(ggufMeta)) {
    if (k.endsWith(".attention.head_count_kv")) {
      if (Array.isArray(v)) {
        const positive = v.filter((x) => Number(x) > 0).map(Number);
        if (kvAttentionLayers === null) kvAttentionLayers = positive.length;
        if (headCountKv === null) {
          headCountKv = positive.length
            ? Math.max(1, Math.round(positive.reduce((a, b) => a + b, 0) / positive.length))
            : 0;
        }
      } else if (Number(v) > 0 && headCountKv === null) {
        headCountKv = Number(v);
      }
    } else if (k.endsWith(".attention.head_count") && !Array.isArray(v) && Number(v) > 0) {
      headCount = Number(v);
    } else if (k.endsWith(".attention.key_length") && Number(v) > 0 && !keyLength) {
      keyLength = Number(v);
    } else if (k.endsWith(".attention.value_length") && Number(v) > 0 && !valueLength) {
      valueLength = Number(v);
    } else if (k.endsWith(".full_attention_interval") && Number(v) >= 2 && fullAttnInterval === null) {
      fullAttnInterval = Number(v);
    } else if (k.endsWith(".attention.sliding_window") && Number(v) > 0 && !slidingWindow) {
      slidingWindow = Number(v);
    } else if (k.endsWith(".shortconv.l_cache")) {
      hasShortconv = true;
    } else if (k.endsWith(".embedding_length") && Number(v) > 0 && !embLen) {
      embLen = Number(v);
    }
  }

  // Determine attention KV layer count vs recurrent SSM/shortconv layers
  const archOrName = arch || String(model?.name || model?.location || "").toLowerCase();
  const pureRecurrent = /(?:^|[^a-z])(mamba2?|rwkv\d*|xlstm)/.test(archOrName);
  const hybridArch = /(?:^|[^a-z])(lfm2|lfm3|jamba|bamba|zamba|nemotron_h|granitehybrid|qwen3next)/.test(
    archOrName
  );
  let kvLayers = maxLayers;
  if (kvAttentionLayers !== null) {
    kvLayers = Math.min(maxLayers, Math.max(0, kvAttentionLayers));
  } else if (fullAttnInterval !== null && fullAttnInterval >= 2) {
    kvLayers = Math.max(1, Math.floor(maxLayers / fullAttnInterval));
  } else if (pureRecurrent) {
    kvLayers = 0;
  } else if (hybridArch) {
    kvLayers = Math.max(1, Math.round(maxLayers / 4));
  }
  const ssmLayers = Math.max(0, maxLayers - kvLayers);

  const inferredHeadDim = headCount > 0 && embLen > 0 ? Math.round(embLen / headCount) : 128;
  const effKeyLen = keyLength || inferredHeadDim;
  const effValLen = valueLength || effKeyLen;

  return {
    arch,
    kvLayers,
    ssmLayers,
    headCountKv: headCountKv ?? (headCount > 0 ? Math.min(headCount, 8) : null),
    keyLength: effKeyLen,
    valueLength: effValLen,
    slidingWindow,
    hasShortconv: hasShortconv || kvAttentionLayers !== null || /lfm/.test(archOrName),
  };
}

function estimateLlmVram(model, runtime) {
  const maxLayers = getModelMaxLayers(model);
  const offloadLayers =
    runtime.gpu_offload_mode === "cpu"
      ? 0
      : Math.min(maxLayers, Math.max(0, Number(runtime.gpu_layers) || 0));
  const offloadRatio = maxLayers > 0 ? offloadLayers / maxLayers : 0;
  const quant = (model?.quantization || parseQuantization(model?.location || model?.name || "")).toUpperCase();
  const sizeBytes = Number(model?.size_bytes) || 0;
  // Quantization overhead factor + CUDA scratch compute buffer (~280 MB when any layer is on GPU)
  const quantFactor = quant.startsWith("F16") || quant.startsWith("BF16") ? 1.03 : quant.startsWith("Q8") ? 1.04 : 1.05;
  const weightsOnGpu =
    offloadLayers === 0 ? 0 : sizeBytes * offloadRatio * quantFactor + 280 * 1024 * 1024;

  const kvBytesPerElem = { f16: 2.0, q8_0: 1.0625, q4_0: 0.5625 };
  const kBpe = kvBytesPerElem[runtime.cache_type_k] ?? 2.0;
  const vBpe = kvBytesPerElem[runtime.cache_type_v] ?? 2.0;
  const nCtx = Math.max(512, Number(runtime.context_size) || 4096);

  let kvCacheBytes = 0;
  if (offloadLayers > 0) {
    const kv = parseGgufKvLayout(model, maxLayers);
    const effCtx = kv.slidingWindow > 0 ? Math.min(nCtx, kv.slidingWindow) : nCtx;
    let attentionKvBytes = 0;
    if (kv.headCountKv !== null) {
      // Exact GGUF KV cache formula: n_kv_layers * head_count_kv * (key_len * kBpe + val_len * vBpe) * effCtx
      const bytesPerToken = kv.kvLayers * kv.headCountKv * (kv.keyLength * kBpe + kv.valueLength * vBpe);
      attentionKvBytes = bytesPerToken * effCtx * offloadRatio;
    } else if (kv.kvLayers > 0) {
      // Fallback proportional to model size & attention layer ratio when head metadata is absent
      const attnFraction = maxLayers > 0 ? kv.kvLayers / maxLayers : 1;
      const fp16PerToken = Math.max(2048, Math.round((sizeBytes / 40000) * attnFraction));
      attentionKvBytes = fp16PerToken * ((kBpe + vBpe) / 4.0) * effCtx * offloadRatio;
    }
    const ssmStateBytes =
      kv.ssmLayers * (kv.hasShortconv ? 256 * 1024 : 4 * 1024 * 1024) * offloadRatio;
    kvCacheBytes = attentionKvBytes + ssmStateBytes;
  }

  return {
    totalEstBytes: weightsOnGpu + kvCacheBytes,
    weightsOnGpu,
    kvCacheBytes,
    maxLayers,
    offloadLayers,
    sizeBytes,
  };
}

function vramFitAssessment(sizeBytes) {
  const totalVram = gpuTotalVramBytes();
  const totalGb = Math.round(totalVram / 1024 ** 3);
  const est = (Number(sizeBytes) || 0) * 1.18;
  if (est <= totalVram) {
    return { tier: "ok", cls: "badge badge-fit-ok", label: i18n.t("models.fit_vram", { gb: totalGb }) };
  }
  if (est <= totalVram * 1.65) {
    return { tier: "partial", cls: "badge badge-fit-partial", label: i18n.t("models.fit_partial") };
  }
  return { tier: "ram", cls: "badge badge-fit-ram", label: i18n.t("models.fit_ram") };
}

function applyLocalPrefsToUI() {
  const p = state.localPrefs;
  document.body.classList.toggle("density-compact", p.density === "compact");
  if ($("set-auto-title")) $("set-auto-title").checked = Boolean(p.autoTitle);
  if ($("set-density")) $("set-density").value = p.density || "comfortable";
  if ($("set-notify-complete")) $("set-notify-complete").checked = Boolean(p.notifyComplete);
  if ($("set-llm-temp")) {
    $("set-llm-temp").value = String(p.llmTemp);
    $("set-llm-temp-val").textContent = Number(p.llmTemp).toFixed(2);
  }
  if ($("set-llm-max-tokens")) $("set-llm-max-tokens").value = String(p.llmMaxTokens);
  if ($("set-llm-preset")) $("set-llm-preset").value = p.llmPreset || "default";
  if ($("set-llm-system")) $("set-llm-system").value = p.llmSystemPrompt || "";
  if ($("set-img-steps")) $("set-img-steps").value = String(p.imgDefaultSteps);
  if ($("set-img-cfg")) $("set-img-cfg").value = String(p.imgDefaultCfg);

  // Sync Image Studio default steps/cfg when no active generation
  if (!state.activeImageJobId) {
    if ($("img-steps")) {
      $("img-steps").value = String(p.imgDefaultSteps);
      $("img-steps-val").textContent = String(p.imgDefaultSteps);
    }
    if ($("img-cfg")) {
      $("img-cfg").value = String(p.imgDefaultCfg);
      $("img-cfg-val").textContent = Number(p.imgDefaultCfg).toFixed(1);
    }
  }
}

function makeRequestKey() {
  return `web-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/* ---------- Navigation, Layout & Mobile Keyboard ---------- */

function setView(viewName) {
  state.view = viewName;
  for (const sec of document.querySelectorAll(".view")) {
    sec.hidden = sec.id !== `view-${viewName}`;
    sec.classList.toggle("active", !sec.hidden);
  }
  for (const btn of document.querySelectorAll(".nav-item, .bottom-nav-item")) {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("active", active);
    if (btn.hasAttribute("aria-selected")) {
      btn.setAttribute("aria-selected", String(active));
    }
  }
  const titleKey = `nav.${viewName}`;
  $("view-title").textContent = i18n.t(titleKey);
  closeDrawer();

  if (viewName === "images") refreshImagesView();
  if (viewName === "models") refreshModelsView();
  if (viewName === "agents") refreshAgentsView();
  if (viewName === "hardware") refreshHardwareView();
}

function openDrawer() {
  $("app").classList.add("drawer-open");
  $("drawer-backdrop").hidden = false;
}

function closeDrawer() {
  $("app").classList.remove("drawer-open");
  $("drawer-backdrop").hidden = true;
}

function setupViewportAndKeyboard() {
  // Start Advanced Parameters collapsed by default so the full form fits cleanly without scrolling
  const details = $("img-advanced-details");
  if (details) {
    details.open = false;
  }

  // Android virtual keyboard handling via visualViewport
  if (window.visualViewport) {
    const baseHeight = window.innerHeight;
    const onResize = () => {
      const ratio = window.visualViewport.height / Math.max(1, baseHeight);
      const keyboardOpen = window.innerWidth < 768 && ratio < 0.78;
      $("app").classList.toggle("keyboard-open", keyboardOpen);
    };
    window.visualViewport.addEventListener("resize", onResize, { passive: true });
  }
}

function normalizeKeyCombo(e) {
  if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) return null;
  const parts = [];
  if (e.ctrlKey || e.metaKey) parts.push("Ctrl");
  if (e.altKey) parts.push("Alt");
  if (e.shiftKey) parts.push("Shift");
  let key = e.key;
  if (key === " ") key = "Space";
  else if (key.length === 1) key = key.toUpperCase();
  parts.push(key);
  return parts.join("+");
}

function renderShortcutsLists() {
  const editor = $("shortcuts-editor-list");
  const modal = $("shortcuts-modal-list");
  if (editor) {
    editor.textContent = "";
    for (const item of SHORTCUT_META) {
      const current = state.shortcuts[item.id] || DEFAULT_SHORTCUTS[item.id];
      const isRec = state.recordingShortcutId === item.id;
      const btn = el("button", {
        type: "button",
        class: `shortcut-key-btn${isRec ? " recording" : ""}`,
        text: isRec ? i18n.t("settings.shortcuts_recording") : current,
        onclick: () => {
          state.recordingShortcutId = isRec ? null : item.id;
          renderShortcutsLists();
        },
      });
      editor.append(
        el("div", { class: "shortcut-row" }, [
          el("span", { class: "shortcut-action-label", text: i18n.t(item.labelKey) }),
          btn,
        ])
      );
    }
  }
  if (modal) {
    modal.textContent = "";
    const extras = [
      { label: i18n.t("settings.shortcut_send_message"), key: "Enter" },
      { label: i18n.t("settings.shortcut_escape"), key: "Esc" },
    ];
    for (const item of SHORTCUT_META) {
      modal.append(
        el("div", { class: "shortcut-row" }, [
          el("span", { class: "shortcut-action-label", text: i18n.t(item.labelKey) }),
          el("kbd", { text: state.shortcuts[item.id] || DEFAULT_SHORTCUTS[item.id] }),
        ])
      );
    }
    for (const ex of extras) {
      modal.append(
        el("div", { class: "shortcut-row" }, [
          el("span", { class: "shortcut-action-label", text: ex.label }),
          el("kbd", { text: ex.key }),
        ])
      );
    }
  }
}

function openShortcutsModal() {
  renderShortcutsLists();
  $("shortcuts-modal").hidden = false;
}

function closeShortcutsModal() {
  $("shortcuts-modal").hidden = true;
}

async function runShortcutAction(actionId) {
  switch (actionId) {
    case "new_chat":
      await createNewConversation();
      setView("chat");
      $("chat-input").focus();
      break;
    case "focus_chat":
      setView("chat");
      $("chat-input").focus();
      break;
    case "stop_gen":
      if (state.activeTextJobId || state.activeAgentRunId) $("btn-chat-cancel").click();
      else if (state.activeImageJobId) $("btn-img-cancel").click();
      break;
    case "toggle_sidebar":
      $("app").classList.toggle("sidebar-collapsed");
      break;
    case "view_chat": setView("chat"); break;
    case "view_images": setView("images"); break;
    case "view_models": setView("models"); break;
    case "view_agents": setView("agents"); break;
    case "view_hardware": setView("hardware"); break;
    case "view_settings": setView("settings"); break;
    case "generate_image":
      if (state.view === "images") $("image-form").requestSubmit();
      break;
    case "free_vram":
      $("btn-quick-unload").click();
      break;
    case "toggle_theme": {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      try {
        const saved = await api.saveSettings({ ...state.preferences, theme: next });
        await applySettingsState(saved);
      } catch {
        applyTheme(next);
      }
      break;
    }
    case "open_help":
      if ($("shortcuts-modal").hidden) openShortcutsModal();
      else closeShortcutsModal();
      break;
    default:
      break;
  }
}

function setupKeyboardShortcuts() {
  document.addEventListener("keydown", (e) => {
    // Live key-capture recorder in Settings
    if (state.recordingShortcutId) {
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Escape") {
        state.recordingShortcutId = null;
        renderShortcutsLists();
        return;
      }
      const combo = normalizeKeyCombo(e);
      if (!combo) return;
      const conflictEntry = SHORTCUT_META.find(
        (m) => m.id !== state.recordingShortcutId && (state.shortcuts[m.id] || DEFAULT_SHORTCUTS[m.id]) === combo
      );
      if (conflictEntry) {
        toast(
          i18n.t("settings.shortcuts_conflict", {
            key: combo,
            action: i18n.t(conflictEntry.labelKey),
          }),
          "error"
        );
        return;
      }
      state.shortcuts[state.recordingShortcutId] = combo;
      saveJsonStorage(SHORTCUTS_KEY, state.shortcuts);
      state.recordingShortcutId = null;
      renderShortcutsLists();
      toast(i18n.t("settings.shortcuts_saved", { key: combo }), "success");
      return;
    }

    if (e.key === "Escape") {
      if (!$("folder-picker-modal").hidden) closeFolderPicker();
      else if (!$("img-model-modal").hidden) closeImageModelModal();
      else if (!$("shortcuts-modal").hidden) closeShortcutsModal();
      else if (!$("lightbox").hidden) closeLightbox();
      else if (!$("chat-model-drawer").hidden || !$("chat-instructions-drawer").hidden) {
        closeChatDrawers();
      } else closeDrawer();
      return;
    }

    const activeTag = (document.activeElement?.tagName || "").toLowerCase();
    const inEditable = activeTag === "input" || activeTag === "textarea" || activeTag === "select";

    if (!inEditable && e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      openShortcutsModal();
      return;
    }

    const combo = normalizeKeyCombo(e);
    if (!combo) return;

    // When inside an input/textarea, only fire modifier-based shortcuts
    if (inEditable && !e.ctrlKey && !e.metaKey && !e.altKey) return;

    for (const item of SHORTCUT_META) {
      const bound = state.shortcuts[item.id] || DEFAULT_SHORTCUTS[item.id];
      if (bound === combo) {
        if (item.id === "generate_image" && state.view !== "images") continue;
        e.preventDefault();
        runShortcutAction(item.id);
        return;
      }
    }
  });
}

/* ---------- VRAM Status Pill & Indicators ---------- */

function renderVramPill(vram) {
  if (!vram) return;
  state.vram = vram;
  const dot = $("vram-owner-dot");
  const text = $("vram-pill-text");
  const badge = $("vram-switch-badge");

  let dotClass = "dot dot-idle";
  let label = i18n.t("vram.gpu_idle");
  let badgeClass = "badge badge-idle";
  let badgeText = i18n.t("vram.badge_idle");

  if (vram.state === "switching") {
    dotClass = "dot dot-switching";
    label = i18n.t("vram.switching", { target: vram.switching_to || "GPU" });
    badgeClass = "badge badge-switching";
    badgeText = i18n.t("vram.badge_switching", {
      from: vram.switching_from || "",
      to: vram.switching_to || "",
    });
  } else if (vram.state === "unloading") {
    dotClass = "dot dot-switching";
    label = i18n.t("vram.unloading");
    badgeClass = "badge badge-switching";
    badgeText = i18n.t("vram.badge_unloading");
  } else if (vram.owner === "image") {
    dotClass = "dot dot-image";
    label = vram.state === "active" ? i18n.t("vram.gpu_image_active") : i18n.t("vram.gpu_image_warm");
    badgeClass = "badge badge-active";
    badgeText =
      vram.idle_unload_remaining_seconds != null
        ? i18n.t("vram.badge_image_warm", { sec: Math.ceil(vram.idle_unload_remaining_seconds) })
        : i18n.t("vram.badge_image_active");
  } else if (vram.owner === "text") {
    dotClass = "dot dot-text";
    label = i18n.t("vram.gpu_llm");
    badgeClass = "badge badge-idle";
    badgeText = i18n.t("vram.badge_llm");
  }

  const primary = vram.nvidia_devices?.[0];
  if (primary && vram.state !== "switching") {
    const usedGiB = (primary.used_bytes / 1024 ** 3).toFixed(1);
    const totalGiB = (primary.total_bytes / 1024 ** 3).toFixed(1);
    label = `${label} · ${usedGiB}/${totalGiB}G`;
  }

  dot.className = dotClass;
  text.textContent = label;
  if (badge) {
    badge.className = badgeClass;
    badge.textContent = badgeText;
  }

  if (state.view === "hardware") {
    renderHardwareVramDetail();
  }
  updateImagePresetsHeader();
  if (state.view === "images" && state.imageEngine) {
    renderImagePresets(state.imageEngine.presets);
  }
  updateRuntimeVramEstimate(false);
  const idleInfo = $("set-vram-idle-info");
  if (idleInfo && vram.idle_unload_seconds != null) {
    const mins = Math.round(vram.idle_unload_seconds / 60);
    const labelVal =
      vram.idle_unload_seconds <= 0
        ? i18n.t("hardware.idle_0")
        : `${mins} min`;
    idleInfo.textContent = i18n.t("settings.img_idle_info", { val: labelVal });
  }
}

async function refreshVramStatus() {
  try {
    const vram = await api.vramStatus();
    renderVramPill(vram);
  } catch {
    // Ignore transient poll errors
  }
}

/* ---------- Chat & Streaming (rAF-batched, zero full re-renders) ---------- */

function startInlineRename(conv, rowEl) {
  rowEl.textContent = "";
  const input = el("input", {
    type: "text",
    class: "conv-rename-input",
    value: conv.title || "",
    maxlength: "120",
    "aria-label": i18n.t("sidebar.rename"),
  });
  let committed = false;
  const commit = async () => {
    if (committed) return;
    committed = true;
    const nextTitle = input.value.trim();
    if (nextTitle && nextTitle !== conv.title) {
      try {
        const updated = await api.updateConversation(conv.id, { title: nextTitle });
        const target = state.conversations.find((c) => c.id === conv.id);
        if (target) target.title = updated.title;
        toast(i18n.t("sidebar.renamed"), "success");
      } catch (err) {
        toast(err.message, "error");
      }
    }
    renderConversationList();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commit();
    } else if (e.key === "Escape") {
      e.preventDefault();
      committed = true;
      renderConversationList();
    }
  });
  input.addEventListener("blur", commit);
  rowEl.append(input);
  input.focus();
  input.select();
}

function renderConversationList() {
  const list = $("conversation-list");
  list.textContent = "";
  const needle = ($("conv-search").value || "").trim().toLowerCase();
  const filtered = state.conversations.filter(
    (c) => !needle || (c.title || "Untitled").toLowerCase().includes(needle)
  );
  if (!filtered.length) {
    list.append(el("div", { class: "muted-text", text: i18n.t("sidebar.no_conversations") }));
    return;
  }
  for (const conv of filtered) {
    const row = el("div", { class: "conv-row" });
    const btn = el(
      "button",
      {
        type: "button",
        class: `conv-item${conv.id === state.activeConvId ? " active" : ""}`,
        onclick: () => selectConversation(conv.id),
      },
      [
        el("span", { class: "conv-title", text: conv.title || i18n.t("sidebar.new_chat") }),
        el("span", {
          class: "conv-meta",
          text: conv.pinned ? i18n.t("sidebar.pinned") : new Date(conv.updated_at || conv.created_at).toLocaleDateString(),
        }),
      ]
    );
    const renameBtn = el("button", {
      type: "button",
      class: "conv-rename-btn",
      title: i18n.t("sidebar.rename"),
      "aria-label": i18n.t("sidebar.rename"),
      text: "✎",
      onclick: (e) => {
        e.stopPropagation();
        startInlineRename(conv, row);
      },
    });
    row.append(btn, renameBtn);
    list.append(row);
  }
}

function buildMessageElement(msg) {
  const roleClass = msg.role === "user" ? "message-user" : "message-assistant";
  const wrap = el("article", { class: `message ${roleClass}`, "data-msg-id": msg.id || "" });

  if (msg.role === "assistant") {
    const reasoningDetails = el("details", { class: "reasoning-block" }, [
      el("summary", { text: i18n.t("chat.reasoning") }),
      el("div", { class: "reasoning-content", text: msg.reasoning_content || "" }),
    ]);
    reasoningDetails.hidden = !msg.reasoning_content;
    wrap.append(reasoningDetails);
  }

  const bubble = el("div", { class: "message-bubble", text: msg.content || "" });
  wrap.append(bubble);

  const meta = el("div", { class: "message-meta" });
  updateMessageMeta(meta, msg.statistics || msg, msg.model_name);
  wrap.append(meta);
  return wrap;
}

function svgIcon(paths, size = 13) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

const METRIC_ICONS = {
  model: ["M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"],
  speed: ["M13 2L3 14h9l-1 8 10-12h-9l1-8z"],
  latency: ["M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z", "M12 6v6l4 2"],
  tokens: ["M4 9h16", "M4 15h16", "M10 3L8 21", "M16 3l-2 18"],
  device: ["M4 4h16v16H4z", "M9 9h6v6H9z", "M9 1v3", "M15 1v3", "M9 20v3", "M15 20v3"],
  error: ["M12 9v4", "M12 17h.01", "M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"],
};

function makeMetricPill(iconKey, text, extraClass = "") {
  return el("span", { class: `metric-pill${extraClass ? ` ${extraClass}` : ""}` }, [
    svgIcon(METRIC_ICONS[iconKey] || METRIC_ICONS.model, 13),
    document.createTextNode(text),
  ]);
}

function updateMessageMeta(metaNode, stats, modelName) {
  metaNode.textContent = "";
  const frag = document.createDocumentFragment();
  if (modelName) frag.append(makeMetricPill("model", modelName));
  if (stats?.tokens_per_second) {
    frag.append(makeMetricPill("speed", `${Number(stats.tokens_per_second).toFixed(1)} tok/s`));
  }
  if (stats?.ttft_seconds != null) {
    frag.append(makeMetricPill("latency", `TTFT ${Number(stats.ttft_seconds).toFixed(2)}s`));
  }
  if (stats?.output_tokens != null) {
    frag.append(makeMetricPill("tokens", `${stats.output_tokens} tok`));
  }
  if (stats?.execution_device) {
    frag.append(makeMetricPill("device", stats.execution_device));
  }
  if (stats?.error_code) {
    frag.append(makeMetricPill("error", stats.error_code, "metric-pill-error"));
  }
  metaNode.append(frag);
}

/* ---------- Chat Drawers (Model/Runtime/KV-Cache & Custom Instructions) ---------- */

function closeChatDrawers() {
  $("chat-model-drawer").hidden = true;
  $("chat-instructions-drawer").hidden = true;
  $("btn-model-drawer").setAttribute("aria-expanded", "false");
  $("btn-instructions-drawer").setAttribute("aria-expanded", "false");
}

function toggleModelDrawer() {
  const willOpen = $("chat-model-drawer").hidden;
  closeChatDrawers();
  if (willOpen) {
    renderDrawerModelList();
    syncRuntimeControlsFromActive();
    $("chat-model-drawer").hidden = false;
    $("btn-model-drawer").setAttribute("aria-expanded", "true");
    $("drawer-model-search").focus();
  }
}

function toggleInstructionsDrawer() {
  const willOpen = $("chat-instructions-drawer").hidden;
  closeChatDrawers();
  if (willOpen) {
    syncInstructionsUI();
    $("chat-instructions-drawer").hidden = false;
    $("btn-instructions-drawer").setAttribute("aria-expanded", "true");
    $("chat-system-prompt").focus();
  }
}

function updateModelPill() {
  const modelId = $("chat-model-select").value;
  const m = state.textModels.find((item) => item.id === modelId);
  const nameEl = $("model-pill-name");
  const quantEl = $("model-pill-quant");
  const metaEl = $("model-pill-meta");
  if (!m) {
    nameEl.textContent = i18n.t("chat.select_model_pill");
    quantEl.hidden = true;
    metaEl.textContent = "";
    return;
  }
  nameEl.textContent = m.name;
  const quant = m.quantization || parseQuantization(m.location || m.name);
  quantEl.textContent = quant;
  quantEl.hidden = !quant;
  const sizeGb = m.size_bytes ? `${(m.size_bytes / 1024 ** 3).toFixed(1)} GB` : m.backend;
  const kvTag =
    state.chatRuntime.cache_type_k !== "f16" || state.chatRuntime.cache_type_v !== "f16"
      ? ` · KV ${state.chatRuntime.cache_type_k}/${state.chatRuntime.cache_type_v}`
      : "";
  metaEl.textContent = `${sizeGb}${kvTag}`;
}

function updateRuntimeVramEstimate(persist = true) {
  const modelId = $("chat-model-select")?.value || "";
  const activeModel = state.textModels.find((m) => m.id === modelId) || null;
  const maxLayers = getModelMaxLayers(activeModel);
  const layersSlider = $("rt-gpu-layers");
  if (!layersSlider) return;

  if (Number(layersSlider.max) !== maxLayers) {
    layersSlider.max = String(maxLayers);
  }
  const mode = $("rt-gpu-mode").value || "auto";
  const rawLayers = mode === "cpu" ? 0 : Math.min(maxLayers, Math.max(0, Number(layersSlider.value) || 0));
  if (mode === "cpu" && Number(layersSlider.value) !== 0) {
    layersSlider.value = "0";
  }

  const maxCtx = getModelMaxContext(activeModel);
  const ctxSlider = $("rt-ctx");
  if (Number(ctxSlider.max) !== maxCtx) {
    ctxSlider.max = String(maxCtx);
  }
  const ctx = Math.max(2048, Math.min(maxCtx, Number(ctxSlider.value) || 4096));
  if (Number(ctxSlider.value) !== ctx) {
    ctxSlider.value = String(ctx);
  }
  const kvK = $("rt-kv-k").value || "f16";
  const kvV = $("rt-kv-v").value || "f16";
  const temp = Math.max(0, Math.min(2, Number($("rt-temp").value)));
  const maxAuto = Boolean($("rt-max-tokens-auto")?.checked);
  const maxSliderCap = Math.min(1048576, ctx);
  const maxSlider = $("rt-max-tokens");
  if (Number(maxSlider.max) !== maxSliderCap) {
    maxSlider.max = String(maxSliderCap);
  }
  const maxTok = Math.max(128, Math.min(maxSliderCap, Number(maxSlider.value) || 1024));
  if (Number(maxSlider.value) !== maxTok) {
    maxSlider.value = String(maxTok);
  }

  state.chatRuntime = {
    gpu_offload_mode: mode,
    gpu_layers: rawLayers,
    context_size: ctx,
    cache_type_k: kvK,
    cache_type_v: kvV,
    temperature: temp,
    max_tokens: maxTok,
    max_tokens_auto: maxAuto,
  };

  // Update numeric badges & active preset pills
  $("rt-gpu-layers-val").textContent =
    rawLayers === 0
      ? i18n.t("chat.runtime_gpu_cpu")
      : rawLayers >= maxLayers
        ? i18n.t("chat.runtime_gpu_all", { max: maxLayers })
        : `${rawLayers} / ${maxLayers}`;

  $("rt-ctx-val").textContent = String(ctx);
  for (const btn of document.querySelectorAll("#rt-ctx-presets [data-ctx-preset]")) {
    if (btn.dataset.ctxPreset === "max") {
      btn.classList.toggle("active", ctx === maxCtx);
      btn.title = `${maxCtx}`;
    } else {
      const presetVal = Number(btn.dataset.ctxPreset);
      btn.hidden = presetVal > maxCtx;
      btn.classList.toggle("active", presetVal === ctx && ctx !== maxCtx);
    }
  }

  $("rt-temp-val").textContent = temp.toFixed(2);
  for (const btn of document.querySelectorAll("#rt-temp-presets [data-temp-preset]")) {
    btn.classList.toggle("active", Math.abs(Number(btn.dataset.tempPreset) - temp) < 0.001);
  }

  $("rt-max-tokens").disabled = maxAuto;
  $("rt-max-tokens-val").textContent = maxAuto ? i18n.t("chat.runtime_auto_badge") : String(maxTok);
  $("rt-max-tokens-val").title = maxAuto ? String(ctx) : String(maxTok);

  // Live VRAM estimation badge
  const badge = $("rt-vram-estimate");
  if (badge) {
    const est = estimateLlmVram(activeModel, state.chatRuntime);
    const detectedVram = detectedGpuVramBytes();
    badge.title = i18n.t("chat.runtime_vram_breakdown", {
      weights: formatBytes(est.weightsOnGpu),
      kv: formatBytes(est.kvCacheBytes),
    });

    if (mode === "cpu" || est.offloadLayers === 0) {
      const ramGb = (est.sizeBytes / 1024 ** 3).toFixed(2);
      badge.className = "badge vram-est-badge vram-est-ok";
      badge.textContent = i18n.t("chat.runtime_vram_est_cpu", { est: ramGb });
    } else if (detectedVram > 0) {
      const estGb = (est.totalEstBytes / 1024 ** 3).toFixed(2);
      const totGb = (detectedVram / 1024 ** 3).toFixed(1);
      const ratio = est.totalEstBytes / detectedVram;
      const baseText = i18n.t("chat.runtime_vram_est", { est: estGb, total: totGb });
      if (ratio <= 0.92) {
        badge.className = "badge vram-est-badge vram-est-ok";
        badge.textContent = baseText;
      } else if (ratio <= 1.05) {
        badge.className = "badge vram-est-badge vram-est-warn";
        badge.textContent = `${baseText} · ${i18n.t("chat.runtime_vram_tight")}`;
      } else {
        badge.className = "badge vram-est-badge vram-est-over";
        badge.textContent = `${baseText} · ${i18n.t("chat.runtime_vram_spill")}`;
      }
    } else {
      const estGb = (est.totalEstBytes / 1024 ** 3).toFixed(2);
      badge.className = "badge vram-est-badge vram-est-warn";
      badge.textContent = `~${estGb} GB VRAM`;
    }
  }

  if (persist) {
    saveRuntimeForModel(modelId, state.chatRuntime);
  }
  updateModelPill();
}

function syncRuntimeControlsFromActive() {
  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  const modelId = $("chat-model-select").value;
  const activeModel = state.textModels.find((m) => m.id === modelId) || null;
  const maxLayers = getModelMaxLayers(activeModel);
  const savedStore = loadRuntimeStore();
  const savedForModel = (modelId && savedStore.models[modelId]) || {};
  const merged = {
    ...state.chatRuntime,
    ...(savedStore.global || {}),
    ...(activeModel?.parameters || {}),
    ...(activeConv?.parameters || {}),
    ...savedForModel,
  };
  const maxCtx = getModelMaxContext(activeModel);
  const mode = merged.gpu_offload_mode || (merged.device === "cpu" ? "cpu" : "auto");
  const rawLayers = merged.gpu_layers ?? (mode === "cpu" ? 0 : maxLayers);
  const layers = mode === "cpu" ? 0 : Math.min(maxLayers, Math.max(0, Number(rawLayers) || 0));
  const ctx = Math.max(2048, Math.min(maxCtx, Number(merged.context_size) || 4096));
  const kvK = merged.cache_type_k || "f16";
  const kvV = merged.cache_type_v || "f16";
  const temp = merged.temperature ?? state.localPrefs.llmTemp ?? 0.7;
  const maxAuto = Boolean(merged.max_tokens_auto || merged.max_tokens === null || merged.max_tokens === -1);
  const fallbackTok = state.localPrefs.llmMaxTokens ?? 1024;
  const rawMaxTok =
    merged.max_tokens != null && Number(merged.max_tokens) > 0 ? Number(merged.max_tokens) : fallbackTok;
  const maxSliderCap = Math.min(1048576, ctx);
  const maxTok = Math.max(128, Math.min(maxSliderCap, rawMaxTok));

  $("rt-gpu-mode").value = mode;
  $("rt-gpu-layers").max = String(maxLayers);
  $("rt-gpu-layers").value = String(layers);
  $("rt-ctx").max = String(maxCtx);
  $("rt-ctx").value = String(ctx);
  $("rt-kv-k").value = kvK;
  $("rt-kv-v").value = kvV;
  $("rt-temp").value = String(temp);
  $("rt-max-tokens").max = String(maxSliderCap);
  $("rt-max-tokens").value = String(maxTok);
  $("rt-max-tokens-auto").checked = maxAuto;
  updateRuntimeVramEstimate(false);
}

function renderDrawerModelList() {
  const list = $("drawer-model-list");
  if (!list) return;
  list.textContent = "";
  const needle = ($("drawer-model-search").value || "").trim().toLowerCase();
  const activeId = $("chat-model-select").value;
  const models = state.textModels.filter(
    (m) =>
      !needle ||
      m.name.toLowerCase().includes(needle) ||
      (m.quantization || "").toLowerCase().includes(needle) ||
      (m.location || "").toLowerCase().includes(needle)
  );
  if (!models.length) {
    list.append(el("p", { class: "muted-text", text: i18n.t("models.no_llm") }));
    return;
  }
  for (const m of models) {
    const quant = m.quantization || parseQuantization(m.location || m.name);
    const fit = m.size_bytes ? vramFitAssessment(m.size_bytes) : null;
    const gb = m.size_bytes ? `${(m.size_bytes / 1024 ** 3).toFixed(2)} GB` : m.backend;
    const item = el(
      "button",
      {
        type: "button",
        class: `drawer-model-item${m.id === activeId ? " active" : ""}`,
        onclick: async () => {
          $("chat-model-select").value = m.id;
          syncRuntimeControlsFromActive();
          renderDrawerModelList();
          if (state.activeConvId) {
            try {
              const updated = await api.updateConversation(state.activeConvId, { model_id: m.id });
              const c = state.conversations.find((x) => x.id === state.activeConvId);
              if (c) c.model_id = updated.model_id;
            } catch {
              // Ignore if busy
            }
          }
        },
      },
      [
        el("span", { class: "list-row-title", text: m.name }),
        el("div", { class: "hf-tags" }, [
          el("span", { class: "badge badge-quant", text: quant }),
          el("span", { class: "mono-tag", text: gb }),
          fit ? el("span", { class: fit.cls, text: fit.label }) : null,
        ]),
      ]
    );
    list.append(item);
  }
}

function getEffectiveSystemPrompt() {
  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  if (state.chatSystemPromptOverride !== null) return state.chatSystemPromptOverride;
  if (activeConv?.parameters?.system_prompt) return activeConv.parameters.system_prompt;
  return state.localPrefs.llmSystemPrompt || "";
}

function updateInstructionsIndicator() {
  const dot = $("instructions-active-dot");
  if (!dot) return;
  dot.hidden = !getEffectiveSystemPrompt().trim();
}

function syncInstructionsUI() {
  const scope = $("instructions-scope").value || "chat";
  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  const val =
    scope === "global"
      ? state.localPrefs.llmSystemPrompt || ""
      : state.chatSystemPromptOverride !== null
        ? state.chatSystemPromptOverride
        : activeConv?.parameters?.system_prompt || state.localPrefs.llmSystemPrompt || "";
  $("chat-system-prompt").value = val;
  updateInstructionsIndicator();
}

let instructionsSaveTimer = 0;
async function persistInstructionsNow(showToast = false) {
  const scope = $("instructions-scope").value || "chat";
  const text = $("chat-system-prompt").value.trim();
  if (scope === "global") {
    state.localPrefs.llmSystemPrompt = text;
    state.localPrefs.llmPreset = "custom";
    saveJsonStorage(LOCAL_PREFS_KEY, state.localPrefs);
    applyLocalPrefsToUI();
  } else {
    state.chatSystemPromptOverride = text;
    if (state.activeConvId) {
      const conv = state.conversations.find((c) => c.id === state.activeConvId);
      const nextParams = { ...(conv?.parameters || {}), system_prompt: text };
      try {
        const updated = await api.updateConversation(state.activeConvId, { parameters: nextParams });
        if (conv) conv.parameters = updated.parameters;
      } catch {
        // Conversation may be busy; override still applies on next send
      }
    }
  }
  updateInstructionsIndicator();
  if (showToast) toast(i18n.t("chat.instructions_saved"), "success");
}

/* ---------- Visual Folder Picker Modal ---------- */

async function loadFolderPicker(path = "") {
  const list = $("folder-picker-list");
  list.textContent = "…";
  try {
    const data = await api.browseDirectories(path);
    state.folderPickerCurrent = data.current;
    state.folderPickerParent = data.parent;
    state.folderPickerHome = data.home;
    $("folder-picker-current").textContent = data.current;
    $("btn-folder-up").disabled = !data.parent;
    list.textContent = "";
    if (!data.entries.length) {
      list.append(el("p", { class: "muted-text", text: i18n.t("folder.empty") }));
      return;
    }
    for (const entry of data.entries) {
      list.append(
        el(
          "button",
          {
            type: "button",
            class: "folder-entry-btn",
            onclick: () => loadFolderPicker(entry.path),
          },
          [
            svgIcon(["M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"], 16),
            el("span", { text: entry.name }),
          ]
        )
      );
    }
  } catch (err) {
    list.textContent = "";
    toast(err.message, "error");
  }
}

function openFolderPicker(options = {}) {
  const opts = options && typeof options === "object" && !(options instanceof Event) ? options : {};
  state.folderPickerOnSelect = typeof opts.onSelect === "function" ? opts.onSelect : null;
  $("folder-picker-modal").hidden = false;
  const initial =
    typeof opts.initialPath === "string"
      ? opts.initialPath.trim()
      : ($("agent-folder-path")?.value || "").trim();
  loadFolderPicker(initial);
}

function closeFolderPicker() {
  $("folder-picker-modal").hidden = true;
  state.folderPickerOnSelect = null;
}

function flushStreamFrame() {
  state.streamRaf = 0;
  const pending = state.streamPending;
  const node = state.streamNode;
  if (!pending || !node) return;
  state.streamPending = null;

  const box = $("chat-messages");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;

  const bubble = node.querySelector(".message-bubble");
  if (bubble) bubble.textContent = pending.content || (pending.state === "running" ? "…" : "");

  const rBlock = node.querySelector(".reasoning-block");
  if (rBlock && pending.reasoning_content) {
    rBlock.hidden = false;
    rBlock.querySelector(".reasoning-content").textContent = pending.reasoning_content;
  }

  const meta = node.querySelector(".message-meta");
  if (meta) updateMessageMeta(meta, pending, pending.model_name);

  if (nearBottom) {
    box.scrollTop = box.scrollHeight;
  }
}

function scheduleStreamUpdate(record) {
  state.streamPending = record;
  if (!state.streamRaf) {
    state.streamRaf = requestAnimationFrame(flushStreamFrame);
  }
}

function stopAgentPolling() {
  if (state.activeAgentPollTimer) {
    clearTimeout(state.activeAgentPollTimer);
    state.activeAgentPollTimer = 0;
  }
  state.activeAgentRunId = null;
}

function buildAgentStepRows(runId, steps, allowApprovalButtons) {
  const list = el("div", { class: "agent-step-list" });
  for (const step of steps) {
    const dur = step.duration_ms != null ? ` · ${(step.duration_ms / 1000).toFixed(1)}s` : "";
    const err = step.error_code ? ` · ${step.error_code}` : "";
    const rowChildren = [
      el("span", { class: "agent-step-tool", text: step.tool || step.id }),
      el("span", { class: "mono-tag", text: `${step.state}${dur}${err}` }),
    ];
    if (allowApprovalButtons && step.state === "awaiting_approval" && step.proposal?.id) {
      const proposalId = step.proposal.id;
      const bar = el("div", { class: "agent-approval-bar" }, [
        el("button", {
          type: "button",
          class: "btn btn-xs btn-primary",
          text: i18n.t("agents.approve"),
          onclick: async (ev) => {
            ev.currentTarget.disabled = true;
            try {
              await api.approveAgentStep(runId, step.id, proposalId, true);
              toast(i18n.t("agents.approval_sent"), "success");
            } catch (e) {
              toast(e.message, "error");
            }
          },
        }),
        el("button", {
          type: "button",
          class: "btn btn-xs btn-ghost",
          text: i18n.t("agents.reject"),
          onclick: async (ev) => {
            ev.currentTarget.disabled = true;
            try {
              await api.approveAgentStep(runId, step.id, proposalId, false);
              toast(i18n.t("agents.approval_sent"));
            } catch (e) {
              toast(e.message, "error");
            }
          },
        }),
      ]);
      rowChildren.push(bar);
    }
    list.append(el("div", { class: "agent-step-row" }, rowChildren));
  }
  return list;
}

function buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams) {
  const defaultPath = snap.requested_folder_path || "";
  const pathInput = el("input", {
    type: "text",
    class: "input input-sm",
    value: defaultPath,
    placeholder: "/home/user/project",
  });
  const writeCheck = el("input", { type: "checkbox" });
  writeCheck.checked = true;

  const grantBtn = el("button", {
    type: "button",
    class: "btn btn-sm btn-primary",
    text: i18n.t("agents.folder_req_grant_resume"),
  });
  const browseBtn = el("button", {
    type: "button",
    class: "btn btn-sm btn-ghost",
    text: i18n.t("agents.browse"),
    onclick: () => {
      openFolderPicker({
        initialPath: pathInput.value.trim(),
        onSelect: (chosen) => {
          pathInput.value = chosen;
        },
      });
    },
  });
  const dismissBtn = el("button", {
    type: "button",
    class: "btn btn-sm btn-ghost",
    text: i18n.t("agents.folder_req_dismiss"),
    onclick: () => card.remove(),
  });

  grantBtn.addEventListener("click", async () => {
    const chosen = pathInput.value.trim();
    if (!chosen) {
      openFolderPicker({
        initialPath: "",
        onSelect: (picked) => {
          pathInput.value = picked;
        },
      });
      return;
    }
    grantBtn.disabled = true;
    try {
      await api.grantAgentFolder(convId, chosen, writeCheck.checked);
      toast(i18n.t("agents.folder_req_resuming"), "success");
      const resumed = await api.retryAgentRun(runId, sharedParams || null);
      card.remove();
      trackAgentRunInline(convId, resumed.id, assistantEl, sharedParams);
    } catch (err) {
      grantBtn.disabled = false;
      toast(err.message, "error");
    }
  });

  const card = el("div", { class: "agent-folder-request-card" }, [
    el("div", { class: "agent-folder-request-title" }, [
      svgIcon(["M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"], 16),
      el("span", { text: i18n.t("agents.folder_req_title") }),
    ]),
    el("p", { class: "muted-text", text: i18n.t("agents.folder_req_desc") }),
    snap.suggested_folder_name
      ? el("span", {
          class: "mono-tag",
          text: i18n.t("agents.folder_req_suggested", { name: snap.suggested_folder_name }),
        })
      : null,
    el("div", { class: "inline-form" }, [pathInput, browseBtn]),
    el("label", { class: "checkbox-label checkbox-compact" }, [
      writeCheck,
      el("span", { text: i18n.t("agents.folder_req_allow_write") }),
    ]),
    el("div", { class: "agent-folder-request-actions" }, [grantBtn, dismissBtn]),
  ]);
  return card;
}

function trackAgentRunInline(convId, runId, assistantEl, sharedParams = null) {
  stopAgentPolling();
  state.activeAgentRunId = runId;
  $("btn-chat-send").disabled = true;
  $("btn-chat-cancel").hidden = false;

  const box = $("chat-messages");
  const bubble = assistantEl.querySelector(".message-bubble");
  const meta = assistantEl.querySelector(".message-meta");

  const renderProgress = (snap) => {
    const steps = snap.steps || [];
    const hasApproval = steps.some((s) => s.state === "awaiting_approval" && s.proposal?.id);
    const headerText =
      snap.state === "queued"
        ? i18n.t("agents.run_queued", { id: runId.slice(0, 8) })
        : hasApproval
          ? i18n.t("agents.run_awaiting_approval")
          : i18n.t("agents.run_running", {
              steps: steps.length,
              limit: snap.step_limit || Number($("agent-max-steps").value) || 8,
            });
    bubble.textContent = "";
    const panel = el("div", { class: "agent-progress-panel" }, [
      el("div", { class: "agent-progress-header" }, [
        el("span", { text: headerText }),
        el("span", { class: "badge badge-active", text: snap.state.toUpperCase() }),
      ]),
      steps.length ? buildAgentStepRows(runId, steps, true) : null,
    ]);
    bubble.append(panel);
    box.scrollTop = box.scrollHeight;
  };

  const pollOnce = async () => {
    if (state.activeAgentRunId !== runId || state.activeConvId !== convId) return;
    try {
      const snap = await api.getAgentRun(runId);
      const terminal = ["completed", "failed", "cancelled", "interrupted"].includes(snap.state);
      if (!terminal) {
        renderProgress(snap);
        state.activeAgentPollTimer = setTimeout(pollOnce, 650);
        return;
      }

      stopAgentPolling();
      $("btn-chat-send").disabled = false;
      $("btn-chat-cancel").hidden = true;

      const steps = snap.steps || [];
      if (steps.length) {
        const existingSummary = assistantEl.querySelector(".agent-steps-summary");
        if (existingSummary) existingSummary.remove();
        const details = el("details", { class: "agent-steps-summary" }, [
          el("summary", { text: i18n.t("agents.run_completed_steps", { count: steps.length }) }),
          buildAgentStepRows(runId, steps, false),
        ]);
        assistantEl.insertBefore(details, bubble);
      }

      const folderPermCodes = ["agent_folder_not_granted", "agent_permission_denied", "agent_invalid_grant"];
      const needsFolderCard = Boolean(
        snap.needs_folder_grant ||
          folderPermCodes.includes(snap.error_code) ||
          steps.some((s) => folderPermCodes.includes(s.error_code))
      );

      if (snap.state === "completed") {
        let finalMsg = null;
        try {
          const msgs = await api.listMessages(convId);
          if (snap.response_message_id) {
            finalMsg = msgs.find((m) => m.id === snap.response_message_id) || null;
          }
          if (!finalMsg) {
            finalMsg = [...msgs].reverse().find((m) => m.role === "assistant") || null;
          }
        } catch {
          // Fallback to empty check below
        }
        bubble.textContent = finalMsg?.content || i18n.t("agents.run_completed_empty");
        if (needsFolderCard) {
          bubble.append(
            el("div", { style: "margin-top: 10px" }, [
              buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams),
            ])
          );
        }
        if (meta) {
          updateMessageMeta(
            meta,
            finalMsg?.statistics || snap.statistics || {},
            finalMsg?.model_name || snap.statistics?.execution_model || ""
          );
        }
        playCompletionChime();
      } else if (snap.state === "cancelled") {
        bubble.textContent = i18n.t("agents.run_cancelled");
      } else if (needsFolderCard) {
        bubble.textContent = "";
        bubble.append(buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams));
        if (meta) updateMessageMeta(meta, snap.statistics || {}, "");
      } else {
        const code = snap.error_code || snap.state;
        bubble.textContent = i18n.t("agents.run_failed", { code });
        if (meta) updateMessageMeta(meta, { ...(snap.statistics || {}), error_code: code }, "");
        toast(i18n.t("agents.run_failed", { code }), "error");
      }

      box.scrollTop = box.scrollHeight;
      refreshVramStatus();
      if (state.view === "agents") refreshAgentsView();
    } catch (err) {
      stopAgentPolling();
      $("btn-chat-send").disabled = false;
      $("btn-chat-cancel").hidden = true;
      toast(err.message, "error");
    }
  };

  state.activeAgentPollTimer = setTimeout(pollOnce, 250);
}

async function selectConversation(convId) {
  stopAgentPolling();
  state.activeConvId = convId;
  state.chatSystemPromptOverride = null;
  renderConversationList();
  closeDrawer();
  const box = $("chat-messages");
  box.textContent = "";
  try {
    const [conv, messages] = await Promise.all([
      api.listConversations().then((list) => list.find((c) => c.id === convId)),
      api.listMessages(convId),
    ]);
    if (conv) {
      const idx = state.conversations.findIndex((c) => c.id === convId);
      if (idx >= 0) state.conversations[idx] = conv;
    }
    if (conv?.model_id) {
      $("chat-model-select").value = conv.model_id;
    }
    syncRuntimeControlsFromActive();
    syncInstructionsUI();
    if (!messages.length) {
      box.append(
        el("div", { class: "empty-state" }, [
          el("h2", { text: conv?.title || i18n.t("sidebar.new_chat") }),
          el("p", { text: i18n.t("chat.empty_conv_desc") }),
        ])
      );
    } else {
      const frag = document.createDocumentFragment();
      for (const msg of messages) frag.append(buildMessageElement(msg));
      box.append(frag);
      box.scrollTop = box.scrollHeight;
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function createNewConversation() {
  const modelId = $("chat-model-select").value || null;
  try {
    const conv = await api.createConversation({ title: "", model_id: modelId });
    state.conversations.unshift(conv);
    await selectConversation(conv.id);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function handleChatSubmit(e) {
  e.preventDefault();
  const input = $("chat-input");
  const content = input.value.trim();
  if (!content) return;

  const modelId = $("chat-model-select").value;
  if (!modelId) {
    toast(i18n.t("chat.select_model_first"), "error");
    return;
  }

  const autoTitle = state.localPrefs.autoTitle ? generateAutoTitle(content) : "";

  if (!state.activeConvId) {
    const conv = await api.createConversation({
      title: autoTitle || "",
      model_id: modelId,
    });
    state.conversations.unshift(conv);
    state.activeConvId = conv.id;
    renderConversationList();
  } else if (state.localPrefs.autoTitle && autoTitle) {
    const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
    if (activeConv && isDefaultChatTitle(activeConv.title)) {
      activeConv.title = autoTitle;
      renderConversationList();
      api.updateConversation(activeConv.id, { title: autoTitle }).catch(() => {});
    }
  }

  const mode = $("chat-mode-select").value;
  input.value = "";
  input.style.height = "auto";

  const box = $("chat-messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();

  box.append(buildMessageElement({ role: "user", content }));

  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  const activeModel = state.textModels.find((m) => m.id === modelId);
  const maxLayers = getModelMaxLayers(activeModel);
  const rt = state.chatRuntime;
  const effectiveSystemPrompt = getEffectiveSystemPrompt().trim();
  const effectiveLayers =
    rt.gpu_offload_mode === "cpu" ? 0 : Number(rt.gpu_layers) >= maxLayers ? 99 : Number(rt.gpu_layers);
  const effectiveMaxTokens = rt.max_tokens_auto ? null : Number(rt.max_tokens) || 1024;
  const sharedParams = {
    ...(activeModel?.parameters || {}),
    ...(activeConv?.parameters || {}),
    gpu_offload_mode: rt.gpu_offload_mode,
    gpu_layers: effectiveLayers,
    device: rt.gpu_offload_mode === "cpu" ? "cpu" : "auto",
    context_size: Number(rt.context_size) || 4096,
    cache_type_k: rt.cache_type_k || "f16",
    cache_type_v: rt.cache_type_v || "f16",
    temperature: Number(rt.temperature),
    max_tokens: effectiveMaxTokens,
    system_prompt: effectiveSystemPrompt,
  };

  if (mode === "agent") {
    try {
      await api.saveAgentSettings(state.activeConvId, {
        mode: "agent",
        max_steps: Number($("agent-max-steps").value) || 8,
        protocol: $("agent-protocol").value || "auto",
        web_access: $("agent-web-access").checked,
      });
      const run = await api.submitAgentRun(state.activeConvId, {
        content,
        model_id: modelId,
        parameters: sharedParams,
      });
      const queuedMsg = i18n.t("agents.run_queued", { id: run.id.slice(0, 8) });
      toast(queuedMsg, "success");
      const assistantEl = buildMessageElement({
        role: "assistant",
        content: queuedMsg,
      });
      box.append(assistantEl);
      box.scrollTop = box.scrollHeight;
      trackAgentRunInline(state.activeConvId, run.id, assistantEl, sharedParams);
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  const assistantEl = buildMessageElement({ role: "assistant", content: "…" });
  box.append(assistantEl);
  box.scrollTop = box.scrollHeight;
  state.streamNode = assistantEl;

  $("btn-chat-send").disabled = true;
  $("btn-chat-cancel").hidden = false;

  try {
    const submitPayload = {
      content,
      model_id: modelId,
      request_key: makeRequestKey(),
      parameters: sharedParams,
    };
    const job = await api.submitGeneration(state.activeConvId, submitPayload);
    state.activeTextJobId = job.id;

    const controller = new AbortController();
    state.activeTextStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/text/generations/${encodeURIComponent(job.id)}/stream?cancel_on_disconnect=false`,
      (snap) => {
        scheduleStreamUpdate(snap);
        if (["completed", "failed", "cancelled", "interrupted"].includes(snap.state)) {
          flushStreamFrame();
          if (snap.state === "completed") {
            playCompletionChime();
          } else if (snap.state === "failed" && snap.error_code) {
            toast(`Generation failed: ${snap.error_code}`, "error");
          }
        }
      },
      controller.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") toast(err.message, "error");
  } finally {
    state.activeTextJobId = null;
    state.activeTextStreamAbort = null;
    state.streamNode = null;
    $("btn-chat-send").disabled = false;
    $("btn-chat-cancel").hidden = true;
    refreshVramStatus();
  }
}

/* ---------- Image Generation Studio ---------- */

function updateResolutionReadout() {
  const w = Number($("img-width").value) || 512;
  const h = Number($("img-height").value) || 512;
  $("img-res-readout").textContent = i18n.t("images.selected_resolution", { w, h });
  const wrap = $("img-presets");
  if (!wrap) return;
  let matched = false;
  for (const b of wrap.querySelectorAll(".preset-btn[data-preset-w]")) {
    const isMatch = Number(b.dataset.presetW) === w && Number(b.dataset.presetH) === h;
    b.classList.toggle("active", isMatch);
    if (isMatch) matched = true;
  }
  const customBtn = wrap.querySelector('.preset-btn[data-preset-id="custom"]');
  if (customBtn) customBtn.classList.toggle("active", !matched);
}

const FALLBACK_IMAGE_PRESETS = [
  { id: "sd15_square", width: 512, height: 512, recommended_steps: 20, recommended_vae_tiling: false },
  { id: "sd15_portrait", width: 512, height: 768, recommended_steps: 22, recommended_vae_tiling: false },
  { id: "sd15_landscape", width: 768, height: 512, recommended_steps: 22, recommended_vae_tiling: false },
  { id: "balanced_square", width: 768, height: 768, recommended_steps: 24, recommended_vae_tiling: true },
  { id: "sdxl_square", width: 1024, height: 1024, recommended_steps: 25, recommended_vae_tiling: true },
  { id: "sdxl_portrait", width: 832, height: 1216, recommended_steps: 25, recommended_vae_tiling: true },
  { id: "sdxl_landscape", width: 1216, height: 832, recommended_steps: 25, recommended_vae_tiling: true },
];

const PRESET_LABEL_KEYS = {
  sd15_square: "images.preset_fast",
  sd15_portrait: "images.preset_portrait",
  sd15_landscape: "images.preset_landscape",
  balanced_square: "images.preset_balanced",
  sdxl_square: "images.preset_sdxl_square",
  sdxl_portrait: "images.preset_sdxl_portrait",
  sdxl_landscape: "images.preset_sdxl_landscape",
};

function updateImagePresetsHeader() {
  const lbl = $("img-presets-label");
  if (!lbl) return;
  const detectedVram = detectedGpuVramBytes();
  if (detectedVram > 0) {
    lbl.textContent = i18n.t("images.presets_detected", { gb: (detectedVram / 1024 ** 3).toFixed(1) });
  } else {
    lbl.textContent = i18n.t("images.presets_cpu");
  }
}

function estimateImagePresetVramBytes(preset) {
  const selectedId = $("img-model-select")?.value || "";
  const imgModel = state.imageModels.find((m) => m.id === selectedId) || null;
  const pixels = (Number(preset.width) || 512) * (Number(preset.height) || 512);
  const isHighRes = pixels >= 1000000;
  const vaeTiling = Boolean($("img-vae-tiling")?.checked ?? preset.recommended_vae_tiling);
  const modelBaseBytes =
    imgModel && imgModel.size_bytes > 50 * 1024 * 1024
      ? imgModel.size_bytes * 1.12
      : (isHighRes ? 6.4 : 2.6) * 1024 ** 3;
  const latentFactor = pixels / (1024 * 1024);
  const activationBytes = latentFactor * (vaeTiling ? 1.15 : 2.35) * 1024 ** 3;
  return modelBaseBytes + activationBytes;
}

function renderImagePresets(presets = []) {
  const wrap = $("img-presets");
  if (!wrap) return;
  wrap.textContent = "";
  updateImagePresetsHeader();

  const list = Array.isArray(presets) && presets.length ? presets : FALLBACK_IMAGE_PRESETS;
  const detectedVram = detectedGpuVramBytes();

  for (const p of list) {
    const labelKey = PRESET_LABEL_KEYS[p.id];
    const subLabel = labelKey ? i18n.t(labelKey) : p.label || `${p.width} × ${p.height}`;
    const isHighRes = (Number(p.width) || 0) * (Number(p.height) || 0) >= 1000000;
    let warnNode = null;
    if (isHighRes && detectedVram > 0) {
      const estBytes = estimateImagePresetVramBytes(p);
      if (estBytes > detectedVram) {
        warnNode = el("span", {
          class: "preset-warn",
          text: estBytes > detectedVram * 1.12 ? i18n.t("images.vram_exceed_warn") : i18n.t("images.vram_high_warn"),
        });
      }
    }

    const btn = el(
      "button",
      {
        type: "button",
        class: "preset-btn",
        "data-preset-id": p.id,
        "data-preset-w": String(p.width),
        "data-preset-h": String(p.height),
        onclick: () => {
          $("img-width").value = p.width;
          $("img-height").value = p.height;
          $("img-steps").value = p.recommended_steps;
          $("img-steps-val").textContent = String(p.recommended_steps);
          $("img-vae-tiling").checked = Boolean(p.recommended_vae_tiling || p.width * p.height >= 768 * 768);
          updateResolutionReadout();
        },
      },
      [
        el("span", { class: "preset-dims", text: `${p.width} × ${p.height}` }),
        el("span", { class: "preset-tier", text: subLabel }),
        warnNode,
      ]
    );
    wrap.append(btn);
  }
  const customBtn = el(
    "button",
    {
      type: "button",
      class: "preset-btn",
      "data-preset-id": "custom",
      onclick: () => {
        const details = $("img-advanced-details");
        if (details) {
          details.open = true;
          details.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        for (const b of wrap.querySelectorAll(".preset-btn")) {
          b.classList.toggle("active", b.dataset.presetId === "custom");
        }
        $("img-width").focus();
        $("img-width").select();
      },
    },
    [
      el("span", { class: "preset-dims", text: i18n.t("images.custom_resolution") }),
      el("span", { class: "preset-tier", text: i18n.t("images.custom_resolution_hint") }),
    ]
  );
  wrap.append(customBtn);
  updateResolutionReadout();
}

function renderImageProgress(job) {
  const card = $("img-progress-card");
  if (!job) {
    card.hidden = true;
    return;
  }
  const terminal = ["completed", "cancelled", "failed", "interrupted"].includes(job.state);
  card.hidden = false;

  const stateText =
    job.state === "failed"
      ? i18n.t("images.state_failed", { code: job.error_code || "error" })
      : i18n.t(`images.state_${job.state}`);
  $("img-progress-status").textContent = stateText;

  const pct = Math.max(0, Math.min(1, Number(job.progress || 0)));
  const pctInt = Math.round(pct * 100);
  const step = Number(job.current_step || 0);
  const total = Number(job.total_steps || 0);
  const elapsed = Number(job.elapsed_seconds || 0);

  $("img-progress-bar").style.transform = `scaleX(${pct})`;
  $("img-progress-aria").setAttribute("aria-valuenow", String(pctInt));
  $("img-progress-metrics").textContent = i18n.t("images.step_progress", {
    step,
    total,
    pct: pctInt,
    elapsed: elapsed.toFixed(1),
  });

  // Live step-rate ETA calculation (starts when diffusion sampling begins so cold model load doesn't skew ETA)
  const etaEl = $("img-progress-eta");
  if (terminal) {
    etaEl.textContent = "";
    state.imgSamplingStartedAt = null;
    state.imgSamplingStartStep = 0;
  } else if (job.state === "running" && step > 0 && total > step) {
    const now = performance.now();
    if (state.imgSamplingStartedAt === null) {
      state.imgSamplingStartedAt = now;
      state.imgSamplingStartStep = step;
    }
    const deltaSteps = step - state.imgSamplingStartStep;
    const sampleSec = (now - state.imgSamplingStartedAt) / 1000;
    const secPerStep = deltaSteps > 0 && sampleSec > 0.1
      ? sampleSec / deltaSteps
      : elapsed > 0
        ? elapsed / step
        : null;
    if (secPerStep && Number.isFinite(secPerStep)) {
      const remSec = secPerStep * (total - step);
      etaEl.textContent = i18n.t("images.eta_remaining", { eta: formatDurationShort(remSec) });
    } else {
      etaEl.textContent = i18n.t("images.eta_calculating");
    }
  } else {
    etaEl.textContent = i18n.t("images.eta_calculating");
  }

  $("img-progress-vram").textContent =
    job.peak_vram_bytes != null
      ? i18n.t("images.vram_peak", { val: formatBytes(job.peak_vram_bytes) })
      : job.vram_freed_before_bytes != null
        ? i18n.t("images.vram_freed", { val: formatBytes(job.vram_freed_before_bytes) })
        : i18n.t("images.vram_monitoring");
  $("btn-img-cancel").hidden = terminal;
  $("btn-img-generate").disabled = !terminal;

  if (terminal) {
    state.activeImageJobId = null;
    if (job.state === "completed") {
      playCompletionChime();
      toast(
        i18n.t("images.completed_toast", {
          sec: Number(job.generation_seconds || job.elapsed_seconds).toFixed(1),
        }),
        "success"
      );
      setTimeout(() => {
        if (!state.activeImageJobId) card.hidden = true;
      }, 2400);
      loadGallery();
    } else if (job.state === "failed") {
      toast(i18n.t("images.state_failed", { code: job.error_code || "unknown" }), "error");
    } else if (job.state === "cancelled") {
      toast(i18n.t("images.cancelled_toast"));
      card.hidden = true;
    }
    refreshVramStatus();
  }
}

async function handleImageSubmit(e) {
  e.preventDefault();
  const modelId = $("img-model-select").value;
  const prompt = $("img-prompt").value.trim();
  if (!modelId) {
    toast(i18n.t("images.select_model_error"), "error");
    return;
  }
  if (!prompt) return;

  const payload = {
    model_id: modelId,
    prompt,
    negative_prompt: $("img-negative").value.trim(),
    width: Number($("img-width").value) || 512,
    height: Number($("img-height").value) || 512,
    steps: Number($("img-steps").value) || 20,
    cfg_scale: Number($("img-cfg").value) || 7.0,
    seed: Number($("img-seed").value),
    sampler: $("img-sampler").value || "euler_a",
    vae_tiling: $("img-vae-tiling").checked,
    clip_on_cpu: $("img-clip-cpu").checked,
    offload_to_cpu: $("img-offload-cpu").checked,
    device: $("img-device").value || "auto",
  };

  try {
    const job = await api.submitImageGeneration(payload);
    state.activeImageJobId = job.id;
    renderImageProgress(job);

    if (state.activeImageStreamAbort) state.activeImageStreamAbort.abort();
    const controller = new AbortController();
    state.activeImageStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/images/generations/${encodeURIComponent(job.id)}/stream`,
      (snap) => renderImageProgress(snap),
      controller.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") {
      toast(err.message, "error");
      $("btn-img-generate").disabled = false;
    }
  }
}

async function loadGallery() {
  const query = $("gallery-search").value.trim();
  try {
    const items = await api.listGallery(query);
    state.gallery = items;
    $("gallery-count").textContent =
      items.length === 0
        ? i18n.t("gallery.count_zero")
        : items.length === 1
          ? i18n.t("gallery.count_one")
          : i18n.t("gallery.count_many", { count: items.length });
    const grid = $("gallery-grid");
    grid.textContent = "";
    if (!items.length) {
      grid.append(
        el("div", { class: "empty-state" }, [
          el("p", { text: query ? i18n.t("gallery.empty_search") : i18n.t("gallery.empty") }),
        ])
      );
      return;
    }
    for (const item of items) {
      const thumb = el("img", {
        class: "gallery-thumb",
        alt: item.prompt.slice(0, 80),
        loading: "lazy",
      });
      api.resolveImageSrc(item.url).then((src) => {
        thumb.src = src;
      });
      const card = el(
        "button",
        {
          type: "button",
          class: "gallery-item",
          onclick: () => openLightbox(item),
        },
        [
          thumb,
          el("div", { class: "gallery-caption" }, [
            el("span", { class: "gallery-prompt", text: item.prompt }),
            el("span", {
              class: "gallery-meta",
              text: `${item.width}×${item.height} · ${item.generation_seconds ?? "—"}s · #${item.seed}`,
            }),
          ]),
        ]
      );
      grid.append(card);
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function openLightbox(item) {
  state.lightboxImage = item;
  $("lightbox-title").textContent = `${item.model_name} (${item.width} × ${item.height})`;
  $("lightbox-prompt").textContent = item.prompt;
  $("lightbox-neg-wrap").hidden = !item.negative_prompt;
  $("lightbox-neg").textContent = item.negative_prompt || "";

  const src = await api.resolveImageSrc(item.url);
  $("lightbox-img").src = src;
  const dl = $("btn-lightbox-download");
  dl.href = api.getToken() ? src : `${item.url}?download=true`;
  dl.setAttribute("download", item.filename);

  const specs = $("lightbox-specs");
  specs.textContent = "";
  const pairs = [
    [i18n.t("lightbox.model"), item.model_name],
    [i18n.t("lightbox.resolution"), `${item.width} × ${item.height}`],
    [i18n.t("lightbox.seed"), String(item.seed)],
    [i18n.t("lightbox.steps_cfg"), `${item.steps} / ${item.cfg_scale}`],
    [i18n.t("lightbox.sampler"), item.sampler],
    [i18n.t("lightbox.device"), item.device || "—"],
    [i18n.t("lightbox.gen_time"), item.generation_seconds != null ? `${item.generation_seconds}s` : "—"],
    [i18n.t("lightbox.model_load"), item.model_load_seconds != null ? `${item.model_load_seconds}s` : "—"],
    [i18n.t("lightbox.peak_vram"), formatBytes(item.peak_vram_bytes)],
    [i18n.t("lightbox.file_size"), formatBytes(item.file_size_bytes)],
  ];
  for (const [k, v] of pairs) {
    specs.append(el("dt", { text: k }), el("dd", { text: v }));
  }
  $("lightbox").hidden = false;
}

function closeLightbox() {
  $("lightbox").hidden = true;
  state.lightboxImage = null;
}

function renderImageDirectories() {
  const dirs = state.imageDirectories?.directories || [];
  const defaultDir = state.imageDirectories?.default_directory || "";
  const removable = new Set(state.imageDirectories?.removable || []);

  for (const barId of ["img-scan-dirs-bar", "set-img-dirs-list"]) {
    const bar = $(barId);
    if (!bar) continue;
    bar.textContent = "";
    if (!dirs.length) continue;
    if (barId === "img-scan-dirs-bar") {
      bar.append(el("span", { text: i18n.t("images.scan_dirs_label") }));
    }
    for (const d of dirs) {
      bar.append(el("span", { class: "img-dir-chip", title: d, text: d }));
    }
  }

  const modalList = $("img-modal-dirs-list");
  if (modalList) {
    modalList.textContent = "";
    for (const d of dirs) {
      const isDefault = d === defaultDir;
      const canRemove = removable.has(d);
      modalList.append(
        el("div", { class: "list-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", { class: "list-row-title mono-tag", text: d }),
            isDefault
              ? el("span", { class: "list-row-sub", text: i18n.t("images.dir_default_badge") })
              : null,
          ]),
          canRemove
            ? el("button", {
                type: "button",
                class: "btn btn-xs btn-ghost btn-danger-text",
                text: i18n.t("models.remove"),
                onclick: async () => {
                  try {
                    state.imageDirectories = await api.removeImageDirectory(d);
                    renderImageDirectories();
                    toast(i18n.t("images.dir_removed"));
                  } catch (err) {
                    toast(err.message, "error");
                  }
                },
              })
            : null,
        ])
      );
    }
  }
}

function renderSelectedImageModelComponents() {
  const box = $("img-model-comp-badges");
  if (!box) return;
  box.textContent = "";
  const selId = $("img-model-select")?.value || "";
  const m = state.imageModels.find((item) => item.id === selId);
  if (!m) {
    box.hidden = true;
    return;
  }
  const hasAny = Boolean(m.use_diffusion_model || m.vae_path || m.llm_path || m.t5xxl_path || m.clip_l_path);
  if (!hasAny) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  if (m.use_diffusion_model) {
    box.append(el("span", { class: "badge badge-quant", text: "--diffusion-model" }));
  }
  const baseName = (p) => String(p || "").split("/").pop();
  if (m.llm_path) box.append(el("span", { class: "mono-tag", title: m.llm_path, text: `LLM: ${baseName(m.llm_path)}` }));
  if (m.t5xxl_path) box.append(el("span", { class: "mono-tag", title: m.t5xxl_path, text: `T5: ${baseName(m.t5xxl_path)}` }));
  if (m.clip_l_path) box.append(el("span", { class: "mono-tag", title: m.clip_l_path, text: `CLIP-L: ${baseName(m.clip_l_path)}` }));
  if (m.vae_path) box.append(el("span", { class: "mono-tag", title: m.vae_path, text: `VAE: ${baseName(m.vae_path)}` }));
}

function openImageModelModal() {
  renderImageDirectories();
  const selId = $("img-model-select")?.value || "";
  const m = state.imageModels.find((item) => item.id === selId) || null;
  $("img-comp-path").value = m?.location || "";
  $("img-comp-arch").value = m?.architecture && ["sdxl", "sd15", "sd3", "flux", "flux2", "z-image"].includes(m.architecture)
    ? m.architecture
    : "";
  $("img-comp-llm").value = m?.llm_path || "";
  $("img-comp-vae").value = m?.vae_path || "";
  $("img-comp-t5xxl").value = m?.t5xxl_path || "";
  $("img-comp-clip-l").value = m?.clip_l_path || "";
  $("img-comp-split").checked = Boolean(m?.use_diffusion_model);
  $("btn-img-comp-save").disabled = !m;
  $("img-model-modal").hidden = false;
}

function closeImageModelModal() {
  $("img-model-modal").hidden = true;
}

async function refreshImagesView() {
  try {
    const [engine, models, dirs] = await Promise.all([
      api.imageEngines(),
      api.listImageModels(),
      api.listImageDirectories().catch(() => state.imageDirectories),
    ]);
    state.imageEngine = engine;
    state.imageModels = models;
    if (dirs) state.imageDirectories = dirs;
    renderImageDirectories();

    const sub = $("sd-engine-subtitle");
    if (engine.info.available) {
      sub.textContent = i18n.t("images.engine_ready", {
        device: engine.cuda_supported ? "CUDA" : "CPU",
        version: engine.info.version || "ready",
      });
    } else {
      sub.textContent = i18n.t("images.engine_missing");
    }

    const samplerSel = $("img-sampler");
    const prevSampler = samplerSel.value || "euler_a";
    samplerSel.textContent = "";
    for (const s of engine.samplers) {
      samplerSel.append(el("option", { value: s, text: s }));
    }
    samplerSel.value = prevSampler;

    const modelSel = $("img-model-select");
    const prevModel = modelSel.value;
    modelSel.textContent = "";
    if (!models.length) {
      modelSel.append(el("option", { value: "", text: i18n.t("images.no_models") }));
    } else {
      for (const m of models) {
        const compTag = m.use_diffusion_model || m.llm_path || m.t5xxl_path ? " · split" : "";
        modelSel.append(
          el("option", {
            value: m.id,
            text: `${m.name} (${m.architecture.toUpperCase()} · ${m.format.toUpperCase()} · ${formatBytes(m.size_bytes)}${compTag})`,
          })
        );
      }
      if (prevModel && models.some((m) => m.id === prevModel)) modelSel.value = prevModel;
    }

    renderSelectedImageModelComponents();
    renderImagePresets(engine.presets);

    await Promise.all([loadGallery(), refreshVramStatus()]);
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- Models View (LLM + Image + Hugging Face) ---------- */

function populateChatModelSelect() {
  const sel = $("chat-model-select");
  const current = sel.value;
  sel.textContent = "";
  if (!state.textModels.length) {
    sel.append(el("option", { value: "", text: i18n.t("chat.no_models") }));
    updateModelPill();
    return;
  }
  for (const m of state.textModels) {
    sel.append(el("option", { value: m.id, text: `${m.name} (${m.backend})` }));
  }
  if (current && state.textModels.some((m) => m.id === current)) {
    sel.value = current;
  }
  syncRuntimeControlsFromActive();
  if (!$("chat-model-drawer").hidden) {
    renderDrawerModelList();
  }
}

async function refreshModelsView() {
  try {
    const [textModels, imageModels, downloads] = await Promise.all([
      api.listTextModels(),
      api.listImageModels(),
      api.listDownloads(),
    ]);
    state.textModels = textModels;
    state.imageModels = imageModels;
    populateChatModelSelect();

    const llmList = $("llm-models-list");
    llmList.textContent = "";
    if (!textModels.length) {
      llmList.append(el("p", { class: "muted-text", text: i18n.t("models.no_llm") }));
    } else {
      for (const m of textModels) {
        const modeSelect = el("select", { class: "select select-compact", "aria-label": "GPU offload mode" }, [
          el("option", { value: "auto", text: i18n.t("models.gpu_auto") }),
          el("option", { value: "max", text: i18n.t("models.gpu_max") }),
          el("option", { value: "cpu", text: i18n.t("models.gpu_cpu") }),
        ]);
        modeSelect.value = m.parameters?.gpu_offload_mode || "auto";
        modeSelect.addEventListener("change", async () => {
          try {
            await api.setModelGpu(m.id, {
              gpu_offload_mode: modeSelect.value,
              gpu_layers: modeSelect.value === "cpu" ? 0 : 99,
              device: modeSelect.value === "cpu" ? "cpu" : "auto",
            });
            toast(`${m.name}: ${modeSelect.value}`, "success");
          } catch (err) {
            toast(err.message, "error");
          }
        });

        const statusSuffix = m.metadata?.file_status && m.metadata.file_status !== "available"
          ? ` · ${m.metadata.file_status}`
          : "";
        llmList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: m.name }),
              el("span", {
                class: "list-row-sub",
                text: `${m.backend} · ${m.format} · ${formatBytes(m.size_bytes)} · ${m.compatibility}${statusSuffix}`,
              }),
            ]),
            el("div", { class: "list-row-actions" }, [
              modeSelect,
              el("button", {
                type: "button",
                class: "btn btn-sm btn-primary",
                text: i18n.t("models.load"),
                onclick: async () => {
                  try {
                    await api.loadTextModel(m.id, {
                      device: modeSelect.value === "cpu" ? "cpu" : "auto",
                      gpu_offload_mode: modeSelect.value,
                      gpu_layers: modeSelect.value === "cpu" ? 0 : 99,
                    });
                    toast(`${m.name}`, "success");
                    refreshVramStatus();
                  } catch (err) {
                    toast(err.message, "error");
                  }
                },
              }),
              el("button", {
                type: "button",
                class: "btn btn-sm btn-ghost",
                text: i18n.t("models.unload"),
                onclick: async () => {
                  try {
                    await api.unloadTextModel(m.id);
                    toast(`${m.name}`);
                    refreshVramStatus();
                  } catch (err) {
                    toast(err.message, "error");
                  }
                },
              }),
            ]),
          ])
        );
      }
    }

    const imgList = $("img-models-list");
    imgList.textContent = "";
    if (!imageModels.length) {
      imgList.append(el("p", { class: "muted-text", text: i18n.t("models.no_img") }));
    } else {
      for (const m of imageModels) {
        imgList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: m.name }),
              el("span", {
                class: "list-row-sub",
                text: `${m.architecture.toUpperCase()} · ${m.format.toUpperCase()} · ${formatBytes(m.size_bytes)}`,
              }),
            ]),
            el("div", { class: "list-row-actions" }, [
              el("button", {
                type: "button",
                class: "btn btn-sm btn-ghost btn-danger-text",
                text: i18n.t("models.remove"),
                onclick: async () => {
                  try {
                    await api.deleteImageModel(m.id);
                    toast(`${m.name}`);
                    refreshModelsView();
                  } catch (err) {
                    toast(err.message, "error");
                  }
                },
              }),
            ]),
          ])
        );
      }
    }

    const dlList = $("downloads-list");
    dlList.textContent = "";
    const visibleDownloads = downloads
      .filter((d) => {
        const isActive = d.state === "running" || d.state === "queued";
        return isActive || !state.dismissedDownloads.has(d.id);
      })
      .slice(0, 12);

    if (!visibleDownloads.length) {
      dlList.append(el("p", { class: "muted-text", text: i18n.t("models.hf_no_downloads") }));
    } else {
      for (const d of visibleDownloads) {
        const repo = d.source?.repository || d.repository || d.model_id || "—";
        const filename = d.source?.filename || d.filename || "—";
        const totalBytes = d.source?.size_bytes ?? d.total_bytes ?? 0;
        const receivedBytes = d.received_bytes ?? d.downloaded_bytes ?? 0;
        const pct =
          typeof d.percent === "number" && Number.isFinite(d.percent)
            ? Math.round(d.percent)
            : totalBytes > 0
              ? Math.round((receivedBytes / totalBytes) * 100)
              : 0;
        const quant = parseQuantization(filename);
        const speedText = d.speed_bytes_per_second
          ? ` · ${formatBytes(d.speed_bytes_per_second)}/s`
          : "";
        const etaText = d.eta_seconds ? ` · ~${formatDurationShort(d.eta_seconds)}` : "";
        const errText = d.error_code ? ` · ${d.error_code}` : "";
        const isActive = d.state === "running" || d.state === "queued";
        const canResume = d.state === "cancelled" || d.state === "failed";
        const actions = [];
        if (isActive) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-sm btn-danger",
              text: i18n.t("models.cancel"),
              onclick: () => api.cancelDownload(d.id).then(refreshModelsView),
            })
          );
        } else {
          if (canResume) {
            actions.push(
              el("button", {
                type: "button",
                class: "btn btn-sm btn-ghost",
                text: i18n.t("models.hf_resume"),
                onclick: () => api.resumeDownload(d.id).then(refreshModelsView),
              })
            );
          }
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-sm btn-ghost",
              text: i18n.t("models.hf_dismiss"),
              onclick: () => {
                state.dismissedDownloads.add(d.id);
                saveDismissedDownloads(state.dismissedDownloads);
                refreshModelsView();
              },
            })
          );
        }
        dlList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: `${repo} / ${filename}` }),
              el("span", {
                class: "list-row-sub",
                text: `${d.state} · ${pct}% (${formatBytes(receivedBytes)} / ${formatBytes(totalBytes)})${speedText}${etaText}${errText}`,
              }),
              el("div", { class: "hf-tags" }, [
                el("span", { class: "badge badge-quant", text: quant }),
              ]),
            ]),
            el("div", { class: "list-row-actions" }, actions),
          ])
        );
      }
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- Agents View ---------- */

async function refreshAgentsView() {
  if (!state.activeConvId) {
    $("agent-folders-list").textContent = "";
    $("agent-folders-list").append(el("p", { class: "muted-text", text: i18n.t("agents.select_conv_first") }));
    $("agent-runs-list").textContent = "";
    $("agent-runs-list").append(el("p", { class: "muted-text", text: i18n.t("agents.no_runs") }));
    return;
  }
  try {
    const [settings, folders, runs] = await Promise.all([
      api.getAgentSettings(state.activeConvId),
      api.listAgentFolders(state.activeConvId),
      api.listAgentRuns(state.activeConvId),
    ]);
    $("agent-mode").value = settings.mode;
    $("agent-max-steps").value = settings.max_steps;
    $("agent-protocol").value = settings.protocol;
    $("agent-web-access").checked = Boolean(settings.web_access);

    const fList = $("agent-folders-list");
    fList.textContent = "";
    if (!folders.length) {
      fList.append(el("p", { class: "muted-text", text: i18n.t("agents.no_folders") }));
    } else {
      for (const g of folders) {
        fList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: g.path }),
              el("span", {
                class: "list-row-sub",
                text: g.allow_write ? i18n.t("agents.read_write") : i18n.t("agents.read_only"),
              }),
            ]),
            el("button", {
              type: "button",
              class: "btn btn-sm btn-danger",
              text: i18n.t("agents.revoke"),
              onclick: () => api.revokeAgentFolder(state.activeConvId, g.id).then(refreshAgentsView),
            }),
          ])
        );
      }
    }

    const rList = $("agent-runs-list");
    rList.textContent = "";
    if (!runs.length) {
      rList.append(el("p", { class: "muted-text", text: i18n.t("agents.no_runs") }));
    } else {
      for (const run of runs.slice(0, 15)) {
        const actions = [];
        if (!["completed", "failed", "cancelled", "interrupted"].includes(run.state)) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-sm btn-danger",
              text: i18n.t("models.cancel"),
              onclick: () => api.cancelAgentRun(run.id).then(refreshAgentsView),
            })
          );
        }
        const pendingStep = (run.steps || []).find((s) => s.state === "awaiting_approval" && s.proposal?.id);
        if (pendingStep) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-sm btn-primary",
              text: i18n.t("agents.approve"),
              onclick: () =>
                api.approveAgentStep(run.id, pendingStep.id, pendingStep.proposal.id, true).then(refreshAgentsView),
            }),
            el("button", {
              type: "button",
              class: "btn btn-sm btn-ghost",
              text: i18n.t("agents.reject"),
              onclick: () =>
                api.approveAgentStep(run.id, pendingStep.id, pendingStep.proposal.id, false).then(refreshAgentsView),
            })
          );
        }
        rList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: `${run.state.toUpperCase()} · ${run.model_name || run.model_id}` }),
              el("span", {
                class: "list-row-sub",
                text: `${i18n.t("agents.steps_count", { count: (run.steps || []).length })}${run.error_code ? ` · ${run.error_code}` : ""}`,
              }),
            ]),
            el("div", { class: "list-row-actions" }, actions),
          ])
        );
      }
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- Hardware & VRAM Telemetry View ---------- */

function renderHardwareVramDetail() {
  const panel = $("vram-detail-panel");
  const vram = state.vram;
  if (!panel || !vram) return;
  panel.textContent = "";

  const primary = vram.nvidia_devices?.[0];
  if (primary) {
    const pct = primary.total_bytes ? Math.min(1, primary.used_bytes / primary.total_bytes) : 0;
    const fill = el("div", { class: "progress-fill" });
    fill.style.transform = `scaleX(${pct})`;
    panel.append(
      el("div", { class: "vram-bar-wrap" }, [
        el("div", { class: "field-row-between" }, [
          el("span", { text: `${primary.name} (Driver ${primary.driver_version})` }),
          el("span", {
            class: "mono-tag",
            text: `${formatBytes(primary.used_bytes)} / ${formatBytes(primary.total_bytes)} (${formatBytes(primary.free_bytes)} free)`,
          }),
        ]),
        el("div", { class: "progress-track" }, [fill]),
      ])
    );
  } else {
    panel.append(el("p", { class: "muted-text", text: "No NVIDIA GPU detected via nvidia-smi." }));
  }

  panel.append(
    el("div", { class: "list-row" }, [
      el("div", { class: "list-row-main" }, [
        el("span", { class: "list-row-title", text: `GPU Owner: ${vram.owner.toUpperCase()} (${vram.state})` }),
        el("span", {
          class: "list-row-sub",
          text: [
            `LLM: ${vram.text_loaded_model || "unloaded"}`,
            `Image: ${vram.image_loaded_model || "unloaded"}`,
            vram.peak_vram_bytes ? `Peak VRAM: ${formatBytes(vram.peak_vram_bytes)}` : null,
            vram.vram_freed_bytes != null
              ? `Last Switch Freed: ${formatBytes(vram.vram_freed_bytes)} (${vram.vram_verified_released ? "verified" : "unverified"})`
              : null,
          ]
            .filter(Boolean)
            .join(" · "),
        }),
      ]),
    ])
  );

  $("vram-idle-select").value = String(Math.round(vram.idle_unload_seconds));
  $("vram-unload-on-text").checked = Boolean(vram.unload_image_on_text);
}

async function refreshHardwareView() {
  try {
    const [diag, vram, textEngines, imgEngine] = await Promise.all([
      api.textDiagnostics(),
      api.vramStatus(),
      api.textEngines(),
      api.imageEngines(),
    ]);
    state.diagnostics = diag;
    state.textEngines = textEngines;
    renderVramPill(vram);

    const kpi = $("hw-kpi-grid");
    kpi.textContent = "";
    const hw = diag.hardware;
    const imgStats = diag.image_stats;
    const primary = vram.nvidia_devices?.[0];
    const cards = [
      {
        label: i18n.t("hardware.kpi_vram"),
        value: primary ? `${(primary.used_bytes / 1024 ** 3).toFixed(2)} GB` : "N/A",
        sub: primary ? `/ ${(primary.total_bytes / 1024 ** 3).toFixed(2)} GB · ${primary.name}` : "CUDA N/A",
      },
      {
        label: i18n.t("hardware.kpi_ram"),
        value: hw.ram_available_bytes ? `${(hw.ram_available_bytes / 1024 ** 3).toFixed(1)} GB` : "—",
        sub: hw.ram_total_bytes ? `/ ${(hw.ram_total_bytes / 1024 ** 3).toFixed(1)} GB · ${hw.cpu_count || "?"} CPU` : hw.cpu_architecture,
      },
      {
        label: i18n.t("hardware.kpi_disk"),
        value: formatBytes(hw.disk_free_bytes),
        sub: "OmniCore",
      },
      {
        label: i18n.t("hardware.kpi_image"),
        value: imgStats?.average_generation_seconds != null ? `${imgStats.average_generation_seconds}s` : String(imgStats?.total_images || 0),
        sub: imgStats?.peak_vram_bytes ? `${i18n.t("lightbox.peak_vram")}: ${formatBytes(imgStats.peak_vram_bytes)}` : `${imgStats?.total_images || 0}`,
      },
    ];
    for (const c of cards) {
      kpi.append(
        el("div", { class: "kpi-card" }, [
          el("span", { class: "kpi-label", text: c.label }),
          el("span", { class: "kpi-value", text: c.value }),
          el("span", { class: "kpi-sub", text: c.sub }),
        ])
      );
    }

    renderHardwareVramDetail();

    const engList = $("engines-diagnostic-list");
    engList.textContent = "";
    for (const e of textEngines) {
      engList.append(
        el("div", { class: "list-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", { class: "list-row-title", text: `${e.info.id} (${e.info.available ? "Available" : "Unavailable"})` }),
            el("span", {
              class: "list-row-sub",
              text: [
                e.info.version || "—",
                e.execution_device ? `Device: ${e.execution_device}` : null,
                e.gpu_offloaded_layers != null ? `Layers: ${e.gpu_offloaded_layers}` : null,
                e.info.resources?.vram_bytes ? `VRAM: ${formatBytes(e.info.resources.vram_bytes)}` : null,
              ]
                .filter(Boolean)
                .join(" · "),
            }),
          ]),
        ])
      );
    }
    engList.append(
      el("div", { class: "list-row" }, [
        el("div", { class: "list-row-main" }, [
          el("span", {
            class: "list-row-title",
            text: `${imgEngine.info.id} (${imgEngine.info.available ? "Available" : "Not Installed"})`,
          }),
          el("span", {
            class: "list-row-sub",
            text: imgEngine.info.available
              ? `${imgEngine.info.version || "ready"} · CUDA: ${imgEngine.cuda_supported ? "Yes" : "No"} · Mode: ${imgEngine.mode || "cli"}`
              : "Install stable-diffusion.cpp (sd-cli CUDA build) or set OMNICORE_SD_CLI",
          }),
        ]),
      ])
    );
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- WebSocket Real-Time Updates ---------- */

function connectRealtimeEvents() {
  if (state.wsHandle) state.wsHandle.close();
  state.wsHandle = api.connectEvents({
    onStatus(status) {
      const pill = $("ws-indicator");
      const text = $("ws-status-text");
      const dot = pill.querySelector(".dot");
      text.textContent =
        status === "connected"
          ? i18n.t("ws.live")
          : status === "connecting"
            ? i18n.t("ws.connecting")
            : i18n.t("ws.offline");
      dot.className = `dot ${status === "connected" ? "dot-image" : status === "connecting" ? "dot-switching" : "dot-error"}`;
    },
    onMessage(ev) {
      if (ev.type === "settings.updated" && ev.settings) {
        applySettingsState(ev.settings);
      } else if (ev.type === "vram.updated" && ev.task) {
        renderVramPill(ev.task);
      } else if (ev.type === "image.updated" && ev.task) {
        if (state.activeImageJobId === ev.task.id) {
          renderImageProgress(ev.task);
        }
      }
    },
  });
}

async function applySettingsState(prefs) {
  state.preferences = prefs;
  applyTheme(prefs.theme);
  $("set-locale").value = prefs.locale;
  $("set-theme").value = prefs.theme;
  $("set-mode").value = prefs.mode;
  try {
    const loc = await api.getLocale(prefs.locale);
    i18n.apply(prefs.locale, loc.messages);
  } catch {
    i18n.apply(prefs.locale, {});
  }
  $("view-title").textContent = i18n.t(`nav.${state.view}`);
  if (state.vram) renderVramPill(state.vram);
  renderConversationList();
  populateChatModelSelect();
  updateModelPill();
  updateRuntimeVramEstimate(false);
  updateImagePresetsHeader();
  renderImageDirectories();
  if (!$("chat-model-drawer").hidden) renderDrawerModelList();
  renderShortcutsLists();
  updateResolutionReadout();
  if (state.view === "images") refreshImagesView();
  if (state.view === "models") refreshModelsView();
  if (state.view === "agents") refreshAgentsView();
  if (state.view === "hardware") refreshHardwareView();
}

/* ---------- Event Listeners & Boot ---------- */

function bindEvents() {
  for (const btn of document.querySelectorAll(".nav-item, .bottom-nav-item")) {
    btn.addEventListener("click", () => setView(btn.dataset.view));
  }
  $("btn-collapse-sidebar").addEventListener("click", () => $("app").classList.toggle("sidebar-collapsed"));
  $("btn-open-drawer").addEventListener("click", openDrawer);
  $("btn-close-drawer").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);
  $("vram-pill").addEventListener("click", () => setView("hardware"));

  const doUnloadAll = async () => {
    toast(i18n.t("vram.releasing"));
    try {
      const vram = await api.unloadVram();
      renderVramPill(vram);
      toast(i18n.t("vram.released"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  $("btn-quick-unload").addEventListener("click", doUnloadAll);
  $("btn-vram-unload-all").addEventListener("click", doUnloadAll);

  // Chat Model/Runtime & Custom Instructions Drawers
  $("btn-model-drawer").addEventListener("click", toggleModelDrawer);
  $("btn-instructions-drawer").addEventListener("click", toggleInstructionsDrawer);
  document.addEventListener("click", (e) => {
    const headerWrap = document.querySelector(".chat-header-wrap");
    if (
      headerWrap &&
      !headerWrap.contains(e.target) &&
      (!$("chat-model-drawer").hidden || !$("chat-instructions-drawer").hidden)
    ) {
      closeChatDrawers();
    }
  });
  $("drawer-model-search").addEventListener("input", renderDrawerModelList);
  $("btn-drawer-scan-models").addEventListener("click", async () => {
    try {
      await api.scanTextModels();
      await refreshModelsView();
      renderDrawerModelList();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("rt-gpu-layers").addEventListener("input", (e) => {
    const val = Number(e.target.value) || 0;
    if (val === 0) {
      $("rt-gpu-mode").value = "cpu";
    } else if ($("rt-gpu-mode").value === "cpu") {
      $("rt-gpu-mode").value = "manual";
    }
    updateRuntimeVramEstimate(true);
  });
  $("rt-gpu-mode").addEventListener("change", (e) => {
    const mode = e.target.value;
    const maxL = Number($("rt-gpu-layers").max) || 32;
    if (mode === "cpu") {
      $("rt-gpu-layers").value = "0";
    } else if (mode === "max" || Number($("rt-gpu-layers").value) === 0) {
      $("rt-gpu-layers").value = String(maxL);
    }
    updateRuntimeVramEstimate(true);
  });
  $("rt-ctx").addEventListener("input", () => updateRuntimeVramEstimate(true));
  for (const btn of document.querySelectorAll("#rt-ctx-presets [data-ctx-preset]")) {
    btn.addEventListener("click", () => {
      const activeModel = state.textModels.find((m) => m.id === $("chat-model-select").value) || null;
      const maxCtx = getModelMaxContext(activeModel);
      $("rt-ctx").max = String(maxCtx);
      $("rt-ctx").value = btn.dataset.ctxPreset === "max" ? String(maxCtx) : btn.dataset.ctxPreset;
      updateRuntimeVramEstimate(true);
    });
  }
  $("rt-kv-k").addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-kv-v").addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-temp").addEventListener("input", () => updateRuntimeVramEstimate(true));
  for (const btn of document.querySelectorAll("#rt-temp-presets [data-temp-preset]")) {
    btn.addEventListener("click", () => {
      $("rt-temp").value = btn.dataset.tempPreset;
      updateRuntimeVramEstimate(true);
    });
  }
  $("rt-max-tokens").addEventListener("input", () => updateRuntimeVramEstimate(true));
  $("rt-max-tokens-auto").addEventListener("change", () => updateRuntimeVramEstimate(true));

  $("chat-runtime-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const modelId = $("chat-model-select").value;
    if (!modelId) {
      toast(i18n.t("chat.select_model_first"), "error");
      return;
    }
    updateRuntimeVramEstimate(true);
    const activeModel = state.textModels.find((m) => m.id === modelId) || null;
    const maxLayers = getModelMaxLayers(activeModel);
    const rt = state.chatRuntime;
    const effectiveLayers =
      rt.gpu_offload_mode === "cpu" ? 0 : rt.gpu_layers >= maxLayers ? 99 : Number(rt.gpu_layers);
    const effectiveMaxTokens = rt.max_tokens_auto ? null : Number(rt.max_tokens) || 1024;

    const loadParams = {
      device: rt.gpu_offload_mode === "cpu" ? "cpu" : "auto",
      gpu_offload_mode: rt.gpu_offload_mode,
      gpu_layers: effectiveLayers,
      context_size: Number(rt.context_size) || 4096,
      cache_type_k: rt.cache_type_k || "f16",
      cache_type_v: rt.cache_type_v || "f16",
      temperature: Number(rt.temperature),
      max_tokens: effectiveMaxTokens,
      system_prompt: getEffectiveSystemPrompt().trim(),
    };
    const btn = $("btn-runtime-apply");
    btn.disabled = true;
    try {
      await api.loadTextModel(modelId, loadParams);
      if (state.activeConvId) {
        try {
          const updated = await api.updateConversation(state.activeConvId, {
            model_id: modelId,
            parameters: loadParams,
          });
          const conv = state.conversations.find((c) => c.id === state.activeConvId);
          if (conv) {
            conv.model_id = updated.model_id;
            conv.parameters = updated.parameters;
          }
        } catch {
          // Ignore if busy
        }
      }
      updateModelPill();
      refreshVramStatus();
      closeChatDrawers();
      toast(i18n.t("chat.runtime_applied"), "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  $("instructions-scope").addEventListener("change", syncInstructionsUI);
  $("btn-instructions-clear").addEventListener("click", () => {
    $("chat-system-prompt").value = "";
    persistInstructionsNow(true);
  });
  for (const btn of document.querySelectorAll("#instructions-presets [data-sys-preset]")) {
    btn.addEventListener("click", () => {
      const key = btn.dataset.sysPreset;
      if (key in SYSTEM_PROMPT_PRESETS) {
        $("chat-system-prompt").value = SYSTEM_PROMPT_PRESETS[key];
        persistInstructionsNow(true);
      }
    });
  }
  $("chat-system-prompt").addEventListener("input", () => {
    const scope = $("instructions-scope").value || "chat";
    const val = $("chat-system-prompt").value.trim();
    if (scope === "chat") state.chatSystemPromptOverride = val;
    const dot = $("instructions-active-dot");
    if (dot) dot.hidden = !(val || getEffectiveSystemPrompt().trim());
    clearTimeout(instructionsSaveTimer);
    instructionsSaveTimer = setTimeout(() => persistInstructionsNow(false), 500);
  });
  $("chat-system-prompt").addEventListener("blur", () => {
    clearTimeout(instructionsSaveTimer);
    persistInstructionsNow(false);
  });

  // Chat
  $("btn-new-chat").addEventListener("click", createNewConversation);
  $("conv-search").addEventListener("input", renderConversationList);
  $("chat-form").addEventListener("submit", handleChatSubmit);
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("chat-form").requestSubmit();
    }
  });
  $("chat-input").addEventListener("input", (e) => {
    e.target.style.height = "auto";
    e.target.style.height = `${Math.min(160, e.target.scrollHeight)}px`;
  });
  $("btn-chat-cancel").addEventListener("click", async () => {
    if (state.activeTextJobId) {
      await api.cancelGeneration(state.activeTextJobId);
      if (state.activeTextStreamAbort) state.activeTextStreamAbort.abort();
      toast(i18n.t("chat.cancelled"));
    } else if (state.activeAgentRunId) {
      const rid = state.activeAgentRunId;
      stopAgentPolling();
      try {
        await api.cancelAgentRun(rid);
      } catch {
        // Ignore if already finished
      }
      $("btn-chat-send").disabled = false;
      $("btn-chat-cancel").hidden = true;
      toast(i18n.t("agents.run_cancelled"));
    }
  });
  $("btn-chat-export").addEventListener("click", async () => {
    if (!state.activeConvId) return;
    try {
      const data = await api.exportConversation(state.activeConvId);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = el("a", { href: URL.createObjectURL(blob), download: `omnicore-chat-${state.activeConvId.slice(0, 8)}.json` });
      a.click();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-chat-delete").addEventListener("click", async () => {
    if (!state.activeConvId) return;
    try {
      await api.deleteConversation(state.activeConvId);
      state.conversations = state.conversations.filter((c) => c.id !== state.activeConvId);
      state.activeConvId = state.conversations[0]?.id || null;
      renderConversationList();
      if (state.activeConvId) selectConversation(state.activeConvId);
      else $("chat-messages").textContent = "";
      toast(i18n.t("chat.deleted"));
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Image Generation
  $("image-form").addEventListener("submit", handleImageSubmit);
  $("img-prompt").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      $("image-form").requestSubmit();
    }
  });
  $("img-steps").addEventListener("input", (e) => ($("img-steps-val").textContent = e.target.value));
  $("img-cfg").addEventListener("input", (e) => ($("img-cfg-val").textContent = Number(e.target.value).toFixed(1)));
  $("img-width").addEventListener("input", updateResolutionReadout);
  $("img-height").addEventListener("input", updateResolutionReadout);
  $("img-model-select").addEventListener("change", () => {
    renderSelectedImageModelComponents();
    renderImagePresets(state.imageEngine?.presets);
  });
  $("img-vae-tiling").addEventListener("change", () => renderImagePresets(state.imageEngine?.presets));
  $("btn-img-manage-dirs").addEventListener("click", openImageModelModal);
  $("btn-set-manage-img-dirs").addEventListener("click", openImageModelModal);
  $("btn-close-img-modal").addEventListener("click", closeImageModelModal);
  $("img-model-modal").addEventListener("click", (e) => {
    if (e.target === $("img-model-modal")) closeImageModelModal();
  });
  $("btn-img-browse-dir").addEventListener("click", () => {
    openFolderPicker({
      initialPath: $("img-add-dir-path").value.trim(),
      onSelect: (chosen) => {
        $("img-add-dir-path").value = chosen;
      },
    });
  });
  $("img-add-dir-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const dirPath = $("img-add-dir-path").value.trim();
    if (!dirPath) return;
    try {
      state.imageDirectories = await api.addImageDirectory(dirPath);
      $("img-add-dir-path").value = "";
      renderImageDirectories();
      await refreshImagesView();
      toast(i18n.t("images.dir_added"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("img-components-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const selId = $("img-model-select")?.value || "";
    if (!selId) {
      toast(i18n.t("images.select_model_error"), "error");
      return;
    }
    const payload = {
      architecture: $("img-comp-arch").value || undefined,
      llm_path: $("img-comp-llm").value.trim(),
      vae_path: $("img-comp-vae").value.trim(),
      t5xxl_path: $("img-comp-t5xxl").value.trim(),
      clip_l_path: $("img-comp-clip-l").value.trim(),
      use_diffusion_model: $("img-comp-split").checked,
    };
    try {
      await api.updateImageModel(selId, payload);
      await refreshImagesView();
      closeImageModelModal();
      toast(i18n.t("images.comp_saved"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-img-comp-import").addEventListener("click", async () => {
    const modelPath = $("img-comp-path").value.trim();
    if (!modelPath) return;
    const payload = {
      path: modelPath,
      architecture: $("img-comp-arch").value || null,
      llm_path: $("img-comp-llm").value.trim() || null,
      vae_path: $("img-comp-vae").value.trim() || null,
      t5xxl_path: $("img-comp-t5xxl").value.trim() || null,
      clip_l_path: $("img-comp-clip-l").value.trim() || null,
      use_diffusion_model: $("img-comp-split").checked,
      refresh_existing: true,
    };
    try {
      await api.importImageModel(payload);
      await refreshImagesView();
      closeImageModelModal();
      toast(i18n.t("images.comp_imported"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-rand-seed").addEventListener("click", () => {
    $("img-seed").value = String(Math.floor(Math.random() * 2147483647) + 1);
  });
  $("btn-img-cancel").addEventListener("click", async () => {
    if (!state.activeImageJobId) return;
    try {
      const rec = await api.cancelImageGeneration(state.activeImageJobId);
      if (state.activeImageStreamAbort) state.activeImageStreamAbort.abort();
      renderImageProgress(rec);
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-scan-img-models").addEventListener("click", () => api.scanImageModels().then(refreshImagesView));
  $("btn-scan-img-models-tab").addEventListener("click", () => api.scanImageModels().then(refreshModelsView));
  $("gallery-search").addEventListener("input", loadGallery);

  // Lightbox
  $("btn-close-lightbox").addEventListener("click", closeLightbox);
  $("lightbox").addEventListener("click", (e) => {
    if (e.target === $("lightbox")) closeLightbox();
  });
  $("btn-lightbox-reuse").addEventListener("click", () => {
    const img = state.lightboxImage;
    if (!img) return;
    $("img-prompt").value = img.prompt;
    $("img-negative").value = img.negative_prompt || "";
    $("img-width").value = img.width;
    $("img-height").value = img.height;
    updateResolutionReadout();
    $("img-steps").value = img.steps;
    $("img-steps-val").textContent = String(img.steps);
    $("img-cfg").value = img.cfg_scale;
    $("img-cfg-val").textContent = Number(img.cfg_scale).toFixed(1);
    $("img-seed").value = img.seed;
    $("img-sampler").value = img.sampler;
    closeLightbox();
    toast(i18n.t("lightbox.reused_toast"), "success");
  });
  $("btn-lightbox-delete").addEventListener("click", async () => {
    if (!state.lightboxImage) return;
    try {
      await api.deleteGalleryImage(state.lightboxImage.id);
      closeLightbox();
      loadGallery();
      toast(i18n.t("lightbox.deleted_toast"));
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Models & Hugging Face
  $("btn-scan-llm").addEventListener("click", () => api.scanTextModels().then(refreshModelsView));
  $("btn-sync-ollama").addEventListener("click", async () => {
    try {
      await api.syncOllama();
      toast("Synced Ollama models", "success");
      refreshModelsView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("img-import-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const path = $("img-import-path").value.trim();
    if (!path) return;
    try {
      await api.importImageModel(path);
      $("img-import-path").value = "";
      toast("Image model imported", "success");
      refreshModelsView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  function renderHfFilesInto(panel, repoName, files) {
    panel.textContent = "";
    const filter = $("hf-file-filter").value || "all";
    let list = files.filter((f) => String(f.filename || "").toLowerCase().endsWith(".gguf"));
    if (filter === "q4_k_m") {
      list = list.filter((f) => parseQuantization(f.filename).includes("Q4_K_M"));
    } else if (filter === "q8_0") {
      list = list.filter((f) => parseQuantization(f.filename).includes("Q8_0"));
    } else if (filter === "fits") {
      list = list.filter((f) => vramFitAssessment(f.size_bytes).tier === "ok");
    }
    if (filter === "smallest") {
      list = [...list].sort((a, b) => (a.size_bytes || 0) - (b.size_bytes || 0));
    }
    if (!list.length) {
      panel.append(el("p", { class: "muted-text", text: i18n.t("models.hf_no_files") }));
      return;
    }
    for (const file of list) {
      const quant = parseQuantization(file.filename);
      const fit = vramFitAssessment(file.size_bytes);
      const gb = (Number(file.size_bytes || 0) / 1024 ** 3).toFixed(2);
      panel.append(
        el("div", { class: "hf-file-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", { class: "list-row-title", text: file.filename }),
            el("div", { class: "hf-tags" }, [
              el("span", { class: "badge badge-quant", text: quant }),
              el("span", { class: "mono-tag", text: `${gb} GB` }),
              el("span", { class: fit.cls, text: fit.label }),
            ]),
          ]),
          el("button", {
            type: "button",
            class: "btn btn-sm btn-primary",
            text: i18n.t("models.hf_download"),
            onclick: async () => {
              try {
                await api.startDownload({
                  repository: repoName,
                  filename: file.filename,
                  revision: file.revision || "main",
                  confirmed: true,
                  expected_size: file.size_bytes,
                });
                toast(`${i18n.t("models.hf_download")}: ${file.filename}`, "success");
                refreshModelsView();
              } catch (err) {
                toast(err.message, "error");
              }
            },
          }),
        ])
      );
    }
  }

  function renderHfRepos() {
    const out = $("hf-results");
    out.textContent = "";
    for (const r of state.hfRepos.slice(0, 12)) {
      const repoName = r.repository || r.id || "—";
      const dlCount = r.downloads ? Number(r.downloads).toLocaleString() : null;
      const subParts = [
        dlCount ? i18n.t("models.hf_downloads_count", { count: dlCount }) : null,
        r.license ? `License: ${r.license}` : null,
      ].filter(Boolean);

      const filesPanel = el("div", { class: "hf-files-panel", hidden: "" });
      const card = el("div", { class: "hf-repo-card" }, [
        el("div", { class: "hf-repo-header" }, [
          el("div", { class: "list-row-main" }, [
            el("span", { class: "list-row-title", text: repoName }),
            el("span", { class: "list-row-sub", text: subParts.join(" · ") }),
          ]),
          el("button", {
            type: "button",
            class: "btn btn-sm btn-ghost",
            text: i18n.t("models.files"),
            onclick: async () => {
              if (!filesPanel.hidden) {
                filesPanel.hidden = true;
                return;
              }
              filesPanel.hidden = false;
              if (state.hfFilesCache.has(repoName)) {
                renderHfFilesInto(filesPanel, repoName, state.hfFilesCache.get(repoName));
                return;
              }
              filesPanel.textContent = i18n.t("models.hf_loading_files");
              try {
                const files = await api.hfFiles(repoName);
                state.hfFilesCache.set(repoName, files);
                renderHfFilesInto(filesPanel, repoName, files);
              } catch (err) {
                filesPanel.textContent = "";
                toast(err.message, "error");
              }
            },
          }),
        ]),
        filesPanel,
      ]);
      out.append(card);
    }
  }

  async function runHfSearch() {
    const q = $("hf-query").value.trim();
    const sort = $("hf-sort").value || "downloads";
    const out = $("hf-results");
    out.textContent = i18n.t("models.hf_loading_files");
    try {
      state.hfRepos = await api.hfSearch(q, sort);
      renderHfRepos();
    } catch (err) {
      out.textContent = "";
      toast(err.message, "error");
    }
  }

  $("hf-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runHfSearch();
  });
  $("hf-sort").addEventListener("change", () => {
    if (state.hfRepos.length || $("hf-query").value.trim()) runHfSearch();
  });
  $("hf-file-filter").addEventListener("change", () => {
    if (state.hfRepos.length) renderHfRepos();
  });
  $("btn-clear-downloads").addEventListener("click", async () => {
    try {
      const dls = await api.listDownloads();
      for (const d of dls) {
        if (d.state !== "running" && d.state !== "queued") {
          state.dismissedDownloads.add(d.id);
        }
      }
      saveDismissedDownloads(state.dismissedDownloads);
      refreshModelsView();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Agents & Visual Folder Picker
  $("agent-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeConvId) return toast(i18n.t("agents.select_conv_first"), "error");
    try {
      await api.saveAgentSettings(state.activeConvId, {
        mode: $("agent-mode").value,
        max_steps: Number($("agent-max-steps").value) || 8,
        protocol: $("agent-protocol").value,
        web_access: $("agent-web-access").checked,
      });
      toast(i18n.t("agents.settings_saved"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("agent-folder-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeConvId) return toast(i18n.t("agents.select_conv_first"), "error");
    const path = $("agent-folder-path").value.trim();
    if (!path) return;
    try {
      await api.grantAgentFolder(state.activeConvId, path);
      $("agent-folder-path").value = "";
      toast(i18n.t("agents.folder_granted"), "success");
      refreshAgentsView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-refresh-agents").addEventListener("click", refreshAgentsView);
  $("btn-browse-folder").addEventListener("click", openFolderPicker);
  $("btn-close-folder-picker").addEventListener("click", closeFolderPicker);
  $("folder-picker-modal").addEventListener("click", (e) => {
    if (e.target === $("folder-picker-modal")) closeFolderPicker();
  });
  $("btn-folder-home").addEventListener("click", () => {
    loadFolderPicker(state.folderPickerHome || "");
  });
  $("btn-folder-up").addEventListener("click", () => {
    if (state.folderPickerParent) loadFolderPicker(state.folderPickerParent);
  });
  $("btn-folder-select").addEventListener("click", () => {
    const chosen = state.folderPickerCurrent;
    const cb = state.folderPickerOnSelect;
    closeFolderPicker();
    if (chosen) {
      if (cb) cb(chosen);
      else $("agent-folder-path").value = chosen;
    }
  });

  // Hardware / VRAM Policy
  $("btn-refresh-hw").addEventListener("click", refreshHardwareView);
  $("vram-config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const vram = await api.updateVramConfig({
        idle_unload_seconds: Number($("vram-idle-select").value),
        unload_image_on_text: $("vram-unload-on-text").checked,
      });
      renderVramPill(vram);
      toast("VRAM policy updated", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Settings & Auth Token
  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const saved = await api.saveSettings({
        locale: $("set-locale").value,
        theme: $("set-theme").value,
        mode: $("set-mode").value,
      });
      await applySettingsState(saved);
      toast(i18n.t("settings.local_saved"), "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Expanded Local Settings
  $("set-llm-temp").addEventListener("input", (e) => {
    $("set-llm-temp-val").textContent = Number(e.target.value).toFixed(2);
  });
  $("set-llm-preset").addEventListener("change", (e) => {
    const preset = e.target.value;
    if (preset in SYSTEM_PROMPT_PRESETS) {
      $("set-llm-system").value = SYSTEM_PROMPT_PRESETS[preset];
    }
  });
  $("set-llm-system").addEventListener("input", () => {
    $("set-llm-preset").value = "custom";
  });
  $("btn-open-hw-vram").addEventListener("click", () => setView("hardware"));
  $("local-prefs-form").addEventListener("submit", (e) => {
    e.preventDefault();
    state.localPrefs = {
      autoTitle: $("set-auto-title").checked,
      density: $("set-density").value || "comfortable",
      notifyComplete: $("set-notify-complete").checked,
      llmTemp: Number($("set-llm-temp").value),
      llmMaxTokens: Math.max(64, Math.min(8192, Number($("set-llm-max-tokens").value) || 1024)),
      llmPreset: $("set-llm-preset").value || "default",
      llmSystemPrompt: $("set-llm-system").value.trim(),
      imgDefaultSteps: Math.max(1, Math.min(80, Number($("set-img-steps").value) || 20)),
      imgDefaultCfg: Math.max(1, Math.min(20, Number($("set-img-cfg").value) || 7.0)),
    };
    saveJsonStorage(LOCAL_PREFS_KEY, state.localPrefs);
    applyLocalPrefsToUI();
    toast(i18n.t("settings.local_saved"), "success");
  });

  // Customizable Shortcuts Reset & Modal
  $("btn-shortcuts-reset").addEventListener("click", () => {
    state.shortcuts = { ...DEFAULT_SHORTCUTS };
    state.recordingShortcutId = null;
    saveJsonStorage(SHORTCUTS_KEY, state.shortcuts);
    renderShortcutsLists();
    toast(i18n.t("settings.shortcuts_reset_toast"), "success");
  });
  $("btn-close-shortcuts").addEventListener("click", closeShortcutsModal);
  $("shortcuts-modal").addEventListener("click", (e) => {
    if (e.target === $("shortcuts-modal")) closeShortcutsModal();
  });

  $("token-form").addEventListener("submit", (e) => {
    e.preventDefault();
    api.setToken($("api-token-input").value);
    $("api-token-input").value = "";
    toast("Token applied — reconnecting…", "success");
    boot();
  });
  $("btn-clear-token").addEventListener("click", () => {
    api.setToken("");
    toast("Token cleared");
    boot();
  });
  $("auth-modal-form").addEventListener("submit", (e) => {
    e.preventDefault();
    api.setToken($("auth-modal-input").value);
    $("auth-modal-input").value = "";
    $("auth-modal").hidden = true;
    boot();
  });
}

async function boot() {
  try {
    const [health, prefs, models, conversations, vram, imgDirs] = await Promise.all([
      api.health(),
      api.getSettings(),
      api.listTextModels(),
      api.listConversations(),
      api.vramStatus(),
      api.listImageDirectories().catch(() => state.imageDirectories),
    ]);
    if (imgDirs) {
      state.imageDirectories = imgDirs;
      renderImageDirectories();
    }
    $("app-version").textContent = "v1.1.0-rc.1";
    $("app-version").title = `Backend API v${health.version}`;
    await applySettingsState(prefs);
    state.textModels = models;
    populateChatModelSelect();
    state.conversations = conversations;
    if (conversations.length && !state.activeConvId) {
      await selectConversation(conversations[0].id);
    } else {
      renderConversationList();
      syncRuntimeControlsFromActive();
      syncInstructionsUI();
    }
    updateModelPill();
    updateInstructionsIndicator();
    renderVramPill(vram);
    connectRealtimeEvents();
  } catch (err) {
    if (err.status !== 401) {
      toast(err.message || "Failed to connect to OmniCore backend", "error");
    }
  }
}

setupViewportAndKeyboard();
setupKeyboardShortcuts();
applyLocalPrefsToUI();
renderShortcutsLists();
bindEvents();
boot();
