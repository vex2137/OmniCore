/**
 * OmniCore v1.4.0 Responsive Desktop & Mobile Web UI Controller
 * - Zero-framework, XSS-safe DOM updates
 * - rAF-batched token streaming (no layout thrashing or full-list re-renders)
 * - Full v1.0.0 parity (Chat, Models, HF, Agents, Hardware/CUDA, Settings) + v1.1.0 Image Studio
 */

import { OmniClient } from "./api.js";
import { I18n } from "./i18n.js";

/**
 * The module loads after the static shell. Dynamic IDs can still be absent.
 * @template {string} Id
 * @param {Id} id
 * @returns {import("./dom").ShellElement<Id>}
 */
function $(id) {
  return /** @type {import("./dom").ShellElement<Id>} */ (document.getElementById(id));
}
const i18n = new I18n();

const LOCAL_PREFS_KEY = "omnicore.user_settings";
const SHORTCUTS_KEY = "omnicore.shortcuts";
const DISMISSED_DL_KEY = "omnicore.dismissed_downloads";
const RUNTIME_STORAGE_KEY = "omnicore.model_runtime";
const THINKING_STORAGE_KEY = "omnicore.thinking_enabled";
const INTERNET_STORAGE_KEY = "omnicore.internet_enabled";
const AGENT_ACCESS_MODE_KEY = "omnicore.agent_access_mode";

const SYSTEM_PROMPT_PRESETS = {
  default: "",
  rust_py:
    "You are a senior Rust and Python systems engineer. Deliver idiomatic, type-safe, zero-placeholder production code with concise architectural reasoning.",
  clean_code:
    "Return clean, directly runnable code with zero filler, greetings, or redundant explanations.",
  translator:
    "You are a precise technical and literary translator. Preserve meaning, tone, formatting, and terminology without adding commentary.",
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
  view_videos: "Alt+3",
  view_audio: "Alt+4",
  view_models: "Alt+5",
  view_agents: "Alt+6",
  view_hardware: "Alt+7",
  view_settings: "Alt+8",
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
  { id: "view_videos", labelKey: "settings.shortcut_view_videos" },
  { id: "view_audio", labelKey: "settings.shortcut_view_audio" },
  { id: "view_models", labelKey: "settings.shortcut_view_models" },
  { id: "view_agents", labelKey: "settings.shortcut_view_agents" },
  { id: "view_hardware", labelKey: "settings.shortcut_view_hardware" },
  { id: "view_settings", labelKey: "settings.shortcut_view_settings" },
  { id: "generate_image", labelKey: "settings.shortcut_generate" },
  { id: "free_vram", labelKey: "settings.shortcut_free_vram" },
  { id: "toggle_theme", labelKey: "settings.shortcut_toggle_theme" },
  { id: "open_help", labelKey: "settings.shortcut_open_help" },
];

const SHORTCUT_VIEW_MAP = {
  view_chat: "chat",
  view_images: "images",
  view_videos: "videos",
  view_audio: "audio",
  view_models: "models",
  view_agents: "agents",
  view_hardware: "hardware",
  view_settings: "settings",
};

function loadShortcutsStorage() {
  try {
    const raw = localStorage.getItem(SHORTCUTS_KEY);
    if (!raw) return { ...DEFAULT_SHORTCUTS };
    const saved = JSON.parse(raw);
    if (!saved || typeof saved !== "object") return { ...DEFAULT_SHORTCUTS };
    const merged = { ...DEFAULT_SHORTCUTS, ...saved };
    // Migrate legacy 6-tab default Alt+3..Alt+6 bindings when Videos/Audio were added
    if (
      saved.view_videos === undefined &&
      saved.view_audio === undefined &&
      saved.view_models === "Alt+3" &&
      saved.view_agents === "Alt+4" &&
      saved.view_hardware === "Alt+5" &&
      saved.view_settings === "Alt+6"
    ) {
      merged.view_videos = DEFAULT_SHORTCUTS.view_videos;
      merged.view_audio = DEFAULT_SHORTCUTS.view_audio;
      merged.view_models = DEFAULT_SHORTCUTS.view_models;
      merged.view_agents = DEFAULT_SHORTCUTS.view_agents;
      merged.view_hardware = DEFAULT_SHORTCUTS.view_hardware;
      merged.view_settings = DEFAULT_SHORTCUTS.view_settings;
      saveJsonStorage(SHORTCUTS_KEY, merged);
    }
    return merged;
  } catch {
    return { ...DEFAULT_SHORTCUTS };
  }
}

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

/**
 * @typedef {{id:string, title:string, created_at:string, updated_at:string, model_id?:string|null, parameters: Record<string, unknown> & {system_prompt?:string}, pinned?:boolean}} Chat
 * @typedef {{id:string, content:string, role:string, status:string, generation_id?:string|null, statistics?:object}} ChatMessage
 * @typedef {{id:string, name:string, backend:string, size_bytes:number, location:string, parameters:Record<string, unknown>, metadata:Record<string, unknown>, quantization?:string}} ChatModel
 * @typedef {{id:string, name:string, location:string, architecture:string, size_bytes:number, vae_path?:string, llm_path?:string, t5xxl_path?:string, clip_l_path?:string, use_diffusion_model:boolean}} ImageModel
 * @typedef {{id:string, filename:string, content:string, language:string, version:number, versions:{content:string,version:number}[]}} ChatArtifact
 * @typedef {{id:string, content:string, reasoning_content:string, sequence:number, state:string, input_tokens?:number|null, output_tokens?:number|null, output_tokens_source?:string, finish_reason?:string, error_code?:string, error_detail?:string}} StreamUpdate
 * @typedef {{id:string, kind:string, name:string, size:number, mime:string, status:string, text:string, images:string[], thumbUrl:string|null, width?:number, height?:number, pages?:number|null, duration?:number, truncated?:boolean, error?:string}} Attachment
 * @typedef {{promptTokens:number, generatedTokens:number, totalInputTokens?:number, totalOutputTokens?:number, peakContextTokens?:number}} TurnContext
 * @typedef {{convId: string, modelId: string, sharedParams: object, stopOnSubmit: boolean}} StreamContext
 * @typedef {{id: string, available: boolean, supported_modes?: string[], active_device?: string, memory_mode?: string}} AudioBackend
 */
const state = {
  view: "chat",
  minimalMode: false,
  /** @type {ChatArtifact[]} */
  activeArtifacts: [],
  /** @type {ChatArtifact | null} */
  activeArtifactDetail: null,
  /** @type {string | null} */
  activeArtifactId: null,
  /** @type {number | null} */
  activeArtifactVersion: null,
  /** @type {{running:boolean, available:boolean, model_id?:string, model_name?:string, max_context_length?:number, context_size?:number, context_length?:number, profile_path?:string} | null} */
  strataStatus: null,
  preferences: { locale: "en-US", theme: "dark", mode: "simple" },
  localPrefs: loadJsonStorage(LOCAL_PREFS_KEY, DEFAULT_LOCAL_PREFS),
  shortcuts: loadShortcutsStorage(),
  /** @type {string | null} */
  recordingShortcutId: null,
  dismissedDownloads: loadDismissedDownloads(),
  /** @type {{repository:string, downloads:number, license?:string, url:string}[]} */
  hfRepos: [],
  hfFilesCache: new Map(),
  chatRuntime: {
    gpu_offload_mode: "auto",
    gpu_layers: 32,
    context_size: 4096,
    cache_type_k: "f16",
    cache_type_v: "f16",
    /** @type {boolean | null} */
    kv_offload: null,
    rope_scaling: "auto",
    flash_attention: true,
    /** @type {boolean | null} */
    enable_mmproj: null,
    spec_mode: "auto",
    temperature: 0.7,
    top_p: 0.9,
    min_p: 0.05,
    repeat_penalty: 1.05,
    /** @type {number | null} */
    threads: null,
    /** @type {number | null} */
    max_tokens: null,
  },
  thinkingEnabled: (() => {
    try {
      return localStorage.getItem(THINKING_STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  })(),
  internetEnabled: (() => {
    try {
      return localStorage.getItem(INTERNET_STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  })(),
  agentAccessMode: (() => {
    try {
      const saved = localStorage.getItem(AGENT_ACCESS_MODE_KEY);
      return saved && ["locked", "restricted", "full_access"].includes(saved) ? saved : "restricted";
    } catch {
      return "restricted";
    }
  })(),
  /** @type {ChatMessage[]} */
  activeMessages: [],
  /** @type {Attachment[]} */
  pendingAttachments: [],
  regenVersions: new Map(),
  autoScrollPinned: true,
  lastTurnPromptTokens: 0,
  lastTurnGenTokens: 0,
  lastTurnGeneratedEstimate: false,
  lastTurnProcessedInput: 0,
  lastTurnProcessedOutput: 0,
  lastTurnPeakContext: 0,
  /** @type {string | null} */
  chatSystemPromptOverride: null,
  folderPickerCurrent: "",
  folderPickerParent: null,
  folderPickerHome: "",
  /** @type {((path: string) => void) | null} */
  folderPickerOnSelect: null,
  /** @type {Chat[]} */
  conversations: [],
  /** @type {string | null} */
  activeConvId: null,
  /** @type {ChatModel[]} */
  textModels: [],
  /** @type {ImageModel[]} */
  imageModels: [],
  /** @type {{directories: string[], default_directory: string, removable: string[]}} */
  imageDirectories: { directories: [], default_directory: "", removable: [] },
  imageEngine: null,
  /** @type {{id:string, url:string, prompt:string, negative_prompt:string, width:number, height:number, steps:number, cfg_scale:number, seed:number, sampler:string}[]} */
  gallery: [],
  /** @type {{nvidia_devices?:{total_bytes:number, free_bytes:number, used_bytes:number, name:string, driver_version:string}[], owner:string, state:string, waiting_workloads?:string[], text_loaded_model?:string, image_loaded_model?:string, video_loaded_model?:string, audio_loaded_model?:string, peak_vram_bytes?:number, vram_freed_bytes?:number, vram_verified_released?:boolean, idle_unload_seconds:number, unload_image_on_text:boolean} | null} */
  vram: null,
  diagnostics: null,
  engineStatus: null,
  textEngines: [],
  /** @type {string | null} */
  activeTextJobId: null,
  /** @type {string | null} */
  activeAgentRunId: null,
  /** @type {TurnContext | null} */
  activeAgentContext: null,
  activeAgentPollTimer: 0,
  activeAgentTickTimer: 0,
  /** @type {((snapshot: object) => void) | null} */
  onActiveAgentSnapshot: null,
  /** @type {string | null} */
  activeImageJobId: null,
  /** @type {string | null} */
  lastTerminalImageJobId: null,
  /** @type {number | null} */
  imgSamplingStartedAt: null,
  imgSamplingStartStep: 0,
  /** @type {AbortController | null} */
  activeImageStreamAbort: null,
  videoBackendsInfo: null,
  videoGallery: [],
  /** @type {string | null} */
  activeVideoJobId: null,
  /** @type {string | null} */
  lastTerminalVideoJobId: null,
  /** @type {AbortController | null} */
  activeVideoStreamAbort: null,
  /** @type {{backends: AudioBackend[], default_backend?: string} | null} */
  audioCapabilities: null,
  audioConfig: null,
  audioExtBoxExpanded: false,
  audioDurationUserEdited: false,
  /** @type {number | null} */
  audioElapsedTimer: null,
  audioLastJobSnapshot: null,
  /** @type {number | null} */
  audioJobStartedClientAt: null,
  audioJobs: [],
  audioMode: "tts",
  audioSubmitting: false,
  /** @type {string | null} */
  activeAudioJobId: null,
  /** @type {string | null} */
  lastTerminalAudioJobId: null,
  /** @type {AbortController | null} */
  activeAudioStreamAbort: null,
  /** @type {string | null} */
  selectedAudioJobId: null,
  /** @type {number[] | null} */
  audioWaveformPeaks: null,
  /** @type {AbortController | null} */
  activeTextStreamAbort: null,
  /** @type {AbortController | null} */
  activeTextSubmitAbort: null,
  textGenerationInFlight: false,
  lightboxImage: null,
  /** @type {{close(): void} | null} */
  wsHandle: null,
  // rAF streaming buffer for active assistant message
  /** @type {HTMLElement | null} */
  streamNode: null,
  /** @type {{content: string, reasoning_content?: string} | null} */
  streamMsgObj: null,
  /** @type {StreamUpdate | null} */
  streamPending: null,
  /** @type {StreamUpdate | null} */
  streamLastSnapshot: null,
  /** @type {StreamContext | null} */
  activeStreamContext: null,
  /** @type {(StreamContext & {jobId: string, node: HTMLElement}) | null} */
  pausedGeneration: null,
  pausingGeneration: false,
  streamRaf: 0,
  streamLastMetaAt: 0,
  streamStartedAt: 0,
};

const api = new OmniClient({
  onUnauthorized: () => {
    $("auth-modal").hidden = false;
    $("auth-modal-input").focus();
  },
});

/* ---------- Utilities ---------- */

/** @param {number | null | undefined} bytes */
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

/**
 * @template {keyof HTMLElementTagNameMap} Tag
 * @param {Tag} tag
 * @param {Record<string, unknown>} [attrs]
 * @param {Array<Node | string | null | undefined>} [children]
 * @returns {HTMLElementTagNameMap[Tag]}
 */
function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null) continue;
    if (k === "class") node.className = String(v);
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), (event) => v.call(node, event));
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child == null) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

/** @param {string} message @param {string} [kind] */
function toast(message, kind = "info") {
  const box = $("toast-container");
  const item = el("div", { class: `toast toast-${kind}`, text: message });
  box.append(item);
  setTimeout(() => item.remove(), 4200);
}

async function copyTextToClipboard(text) {
  const value = String(text ?? "");
  if (
    window.isSecureContext &&
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === "function"
  ) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      // Fall through to legacy execCommand fallback (e.g. non-HTTPS LAN, blocked permission,
      // or lost transient user activation after async fetch)
    }
  }
  const prevActive = document.activeElement;
  const host =
    document.querySelector(".modal-overlay:not([hidden]), .artifacts-drawer-overlay:not([hidden])") ||
    document.body;
  try {
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.setAttribute("aria-hidden", "true");
    ta.style.position = "fixed";
    ta.style.top = "0";
    ta.style.left = "-9999px";
    ta.style.width = "1px";
    ta.style.height = "1px";
    ta.style.padding = "0";
    ta.style.border = "0";
    ta.style.opacity = "0";
    ta.style.fontSize = "16px";
    host.append(ta);
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, value.length);
    const ok = document.execCommand("copy");
    ta.remove();
    if (ok) return true;
  } catch {
    // Fall through to Range selection fallback
  } finally {
    if (prevActive && typeof prevActive.focus === "function" && prevActive.isConnected) {
      try {
        prevActive.focus({ preventScroll: true });
      } catch {
        // Ignore focus restore errors
      }
    }
  }
  try {
    const pre = document.createElement("pre");
    pre.textContent = value;
    pre.style.position = "fixed";
    pre.style.top = "0";
    pre.style.left = "-9999px";
    pre.style.opacity = "0";
    pre.style.userSelect = "text";
    host.append(pre);
    const sel = window.getSelection();
    if (sel) {
      const range = document.createRange();
      range.selectNodeContents(pre);
      sel.removeAllRanges();
      sel.addRange(range);
      const ok = document.execCommand("copy");
      sel.removeAllRanges();
      pre.remove();
      return Boolean(ok);
    }
    pre.remove();
  } catch {
    // All clipboard methods failed
  }
  return false;
}

function renderErrorDetailBox(errText) {
  const copyBtn = el("button", {
    type: "button",
    class: "btn btn-xs btn-ghost message-error-copy-btn",
    title: i18n.t("chat.copy_error"),
    text: i18n.t("artifacts.copy"),
    onclick: async (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const ok = await copyTextToClipboard(errText);
      toast(ok ? i18n.t("chat.copied_error") : i18n.t("chat.copy_failed"), ok ? "success" : "error");
    },
  });
  return el("div", { class: "message-error-detail" }, [
    el("span", { class: "message-error-text", text: errText }),
    copyBtn,
  ]);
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

const BASE_DOC_TITLE = document.title || "OmniCore";
let sharedAudioCtx = null;
let hasUnreadTitleBadge = false;

function getUnlockedAudioContext() {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!sharedAudioCtx || sharedAudioCtx.state === "closed") {
    sharedAudioCtx = new AudioCtx();
  }
  if (sharedAudioCtx.state === "suspended") {
    sharedAudioCtx.resume().catch(() => {});
  }
  return sharedAudioCtx;
}

function unlockAudioOnUserGesture() {
  try {
    getUnlockedAudioContext();
  } catch {
    // Ignore autoplay unlock errors
  }
}

document.addEventListener("pointerdown", unlockAudioOnUserGesture, { passive: true });
document.addEventListener("keydown", unlockAudioOnUserGesture, { passive: true });

function clearUnreadTitleBadge() {
  if (!hasUnreadTitleBadge) return;
  hasUnreadTitleBadge = false;
  document.title = BASE_DOC_TITLE;
}

function setUnreadTitleBadge(marker = "●") {
  hasUnreadTitleBadge = true;
  document.title = `${marker} ${BASE_DOC_TITLE}`;
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) clearUnreadTitleBadge();
});
window.addEventListener("focus", clearUnreadTitleBadge);

async function requestNotificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  if (Notification.permission === "granted" || Notification.permission === "denied") {
    return Notification.permission;
  }
  try {
    return await Notification.requestPermission();
  } catch {
    return Notification.permission || "default";
  }
}

function playNotificationChime(kind = "complete", { force = false } = {}) {
  if (!force && !state.localPrefs.notifyComplete) return;
  try {
    const ctx = getUnlockedAudioContext();
    if (!ctx) return;
    const tones =
      kind === "approval"
        ? [
            { freq: 880, start: 0, dur: 0.14, type: "triangle", peak: 0.065 },
            { freq: 1108.73, start: 0.14, dur: 0.2, type: "triangle", peak: 0.065 },
          ]
        : kind === "error"
          ? [
              { freq: 440, start: 0, dur: 0.13, type: "sine", peak: 0.055 },
              { freq: 329.63, start: 0.13, dur: 0.2, type: "sine", peak: 0.055 },
            ]
          : [
              { freq: 587.33, start: 0, dur: 0.13, type: "sine", peak: 0.055 },
              { freq: 880, start: 0.11, dur: 0.24, type: "sine", peak: 0.06 },
            ];
    const now = ctx.currentTime + 0.01;
    for (const note of tones) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = note.type;
      osc.frequency.setValueAtTime(note.freq, now + note.start);
      gain.gain.setValueAtTime(0.0001, now + note.start);
      gain.gain.linearRampToValueAtTime(note.peak, now + note.start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + note.start + note.dur);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + note.start);
      osc.stop(now + note.start + note.dur + 0.02);
    }
  } catch {
    // Ignore audio context autoplay restrictions
  }
}

function playCompletionChime() {
  playNotificationChime("complete");
}

function notifyUser({ title = "OmniCore", body = "", kind = "complete" } = {}) {
  if (!state.localPrefs.notifyComplete) return;
  playNotificationChime(kind);
  if (document.hidden) {
    setUnreadTitleBadge(kind === "approval" ? "● [Zgoda]" : "●");
    try {
      if ("Notification" in window && Notification.permission === "granted") {
        const n = new Notification(title, {
          body: String(body || "").slice(0, 180),
          tag: `omnicore-${kind}`,
        });
        n.onclick = () => {
          window.focus();
          n.close();
        };
      }
    } catch {
      // Ignore Notification constructor restrictions
    }
  }
}

function syncNotifyToggleBtn() {
  const btn = $("btn-notify-toggle");
  if (!btn) return;
  const enabled = Boolean(state.localPrefs.notifyComplete);
  btn.setAttribute("aria-pressed", String(enabled));
  btn.title = enabled
    ? "Powiadomienia włączone — kliknij, aby wyciszyć"
    : "Powiadomienia wyciszone — kliknij, aby włączyć";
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
  if (primary && primary.total_bytes > 0) return Number(primary.total_bytes);
  const diagGpu = state.diagnostics?.hardware?.gpus?.[0];
  if (diagGpu?.vram_total_bytes > 0) return Number(diagGpu.vram_total_bytes);
  if (diagGpu?.total_bytes > 0) return Number(diagGpu.total_bytes);
  return 0;
}

function gpuTotalVramBytes() {
  return detectedGpuVramBytes() || 8 * 1024 ** 3;
}

const CTX_SLIDER_STEPS = 1000;
const CTX_MIN_TOKENS = 512;

function getStrataActiveContext(model) {
  if (!model || model.backend !== "strata") return null;
  const st = state.strataStatus;
  if (
    st &&
    (st.model_id === model.id || (st.model_name && st.model_name === model.location))
  ) {
    const live = Number(st.context_length ?? st.context_size);
    if (Number.isFinite(live) && live >= CTX_MIN_TOKENS) return Math.round(live);
  }
  const metaCtx = Number(model.metadata?.context_length);
  if (Number.isFinite(metaCtx) && metaCtx >= CTX_MIN_TOKENS) return Math.round(metaCtx);
  return 16384;
}

function getModelMaxContext(model) {
  const meta = model?.metadata || {};
  if (model?.backend === "strata") {
    const strataMax = Number(
      meta.max_context_length ?? state.strataStatus?.max_context_length ?? 262144
    );
    const activeCtx = Number(meta.context_length ?? 16384);
    const chosen = Math.max(
      Number.isFinite(strataMax) && strataMax >= CTX_MIN_TOKENS ? strataMax : 262144,
      Number.isFinite(activeCtx) && activeCtx >= CTX_MIN_TOKENS ? activeCtx : 16384
    );
    return Math.min(262144, Math.round(chosen));
  }
  const layoutCtx = Number(meta.layout?.context_length);
  if (Number.isFinite(layoutCtx) && layoutCtx >= CTX_MIN_TOKENS) {
    return Math.min(1048576, Math.round(layoutCtx));
  }
  const ggufMeta = meta.metadata || {};
  const arch = meta.architecture || ggufMeta["general.architecture"];
  if (arch) {
    const direct = Number(ggufMeta[`${arch}.context_length`]);
    if (Number.isFinite(direct) && direct >= CTX_MIN_TOKENS) {
      return Math.min(1048576, Math.round(direct));
    }
  }
  for (const [k, v] of Object.entries(ggufMeta)) {
    if (k.endsWith(".context_length")) {
      const n = Number(v);
      if (Number.isFinite(n) && n >= CTX_MIN_TOKENS) return Math.min(1048576, Math.round(n));
    }
  }
  const top = Number(meta.context_length);
  if (Number.isFinite(top) && top >= CTX_MIN_TOKENS) return Math.min(1048576, Math.round(top));
  return 131072;
}

function getContextSliderMax(model) {
  return Math.max(262144, getModelMaxContext(model));
}

function snapContextTokens(tokens, minCtx, maxCtx) {
  const clamped = Math.max(minCtx, Math.min(maxCtx, Math.round(tokens)));
  if (clamped <= minCtx) return minCtx;
  if (clamped >= maxCtx) return maxCtx;
  const step = clamped < 4096 ? 256 : clamped <= 32768 ? 512 : 1024;
  const snapped = Math.round(clamped / step) * step;
  return Math.max(minCtx, Math.min(maxCtx, snapped));
}

function ctxToSliderPos(tokens, minCtx, maxCtx) {
  if (maxCtx <= minCtx) return 0;
  const clamped = Math.max(minCtx, Math.min(maxCtx, Number(tokens) || minCtx));
  const ratio = (Math.log2(clamped) - Math.log2(minCtx)) / (Math.log2(maxCtx) - Math.log2(minCtx));
  return Math.round(Math.max(0, Math.min(1, ratio)) * CTX_SLIDER_STEPS);
}

function sliderPosToCtx(pos, minCtx, maxCtx) {
  if (maxCtx <= minCtx) return minCtx;
  const ratio = Math.max(0, Math.min(1, Number(pos) / CTX_SLIDER_STEPS));
  if (ratio <= 0) return minCtx;
  if (ratio >= 1) return maxCtx;
  const raw = 2 ** (Math.log2(minCtx) + ratio * (Math.log2(maxCtx) - Math.log2(minCtx)));
  return snapContextTokens(raw, minCtx, maxCtx);
}

function isLikelyMoeModel(model) {
  const meta = model?.metadata || {};
  const ggufMeta = meta.metadata || {};
  for (const [k, v] of Object.entries(ggufMeta)) {
    if (k.endsWith(".expert_count") && Number(v) > 1) return true;
  }
  const label = `${model?.name || ""} ${model?.location || ""}`;
  return /(?:^|[-_.])(?:a\d+(?:\.\d+)?b|moe|\d+x\d+(?:\.\d+)?b)(?:$|[-_.])/i.test(label);
}

function defaultSafeContextForModel(model) {
  const maxCtx = getModelMaxContext(model);
  if (!model) return Math.min(maxCtx, 4096);
  if (model.backend === "strata") {
    return Math.min(maxCtx, getStrataActiveContext(model) || 16384);
  }
  const vramBytes = gpuTotalVramBytes();
  const sizeBytes = Number(model.size_bytes) || 0;
  if (isLikelyMoeModel(model) && sizeBytes > 6 * 1024 ** 3) {
    return Math.min(maxCtx, 16384);
  }
  if (sizeBytes > vramBytes * 0.9) {
    return Math.min(maxCtx, 8192);
  }
  if (sizeBytes > vramBytes * 0.6) {
    return Math.min(maxCtx, 8192);
  }
  return Math.min(maxCtx, 16384);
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

  const kvBytesPerElem = {
    f16: 2.0,
    q8_0: 1.0625,
    q5_1: 0.75,
    q5_0: 0.6875,
    q4_1: 0.625,
    q4_0: 0.5625,
    iq4_nl: 0.5625,
  };
  const kBpe = kvBytesPerElem[runtime.cache_type_k] ?? 2.0;
  const vBpe = kvBytesPerElem[runtime.cache_type_v] ?? 2.0;
  const nCtx = Math.max(512, Number(runtime.context_size) || 4096);
  const kvInRam = runtime.kv_offload === false;

  let kvCacheBytes = 0;
  if (offloadLayers > 0) {
    const kv = parseGgufKvLayout(model, maxLayers);
    const effCtx = kv.slidingWindow > 0 ? Math.min(nCtx, kv.slidingWindow) : nCtx;
    let attentionKvBytes = 0;
    if (!kvInRam) {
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
  syncNotifyToggleBtn();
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

const MINIMAL_MODE_STORAGE_KEY = "omnicore.minimal_mode";
const MINIMAL_ALLOWED_VIEWS = new Set(["chat", "models", "settings"]);

function loadMinimalModePref() {
  try {
    return localStorage.getItem(MINIMAL_MODE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function syncMinimalModeButton() {
  const btn = $("btn-minimal-mode");
  if (!btn) return;
  const active = Boolean(state.minimalMode);
  btn.classList.toggle("active", active);
  btn.setAttribute("aria-pressed", String(active));
  const titleKey = active ? "sidebar.minimal_mode_on" : "sidebar.minimal_mode_off";
  btn.title = i18n.t(titleKey);
  btn.setAttribute("aria-label", i18n.t("sidebar.minimal_mode_label"));
}

function applyMinimalMode(enabled, { persist = true } = {}) {
  const active = Boolean(enabled);
  state.minimalMode = active;
  if (persist) {
    try {
      localStorage.setItem(MINIMAL_MODE_STORAGE_KEY, active ? "1" : "0");
    } catch {
      // Ignore storage errors in restricted contexts
    }
  }
  const appEl = $("app");
  if (appEl) appEl.classList.toggle("minimal-mode", active);
  for (const btn of document.querySelectorAll(".nav-item, .bottom-nav-item")) {
    const view = btn.dataset.view;
    if (view && !MINIMAL_ALLOWED_VIEWS.has(view)) {
      btn.hidden = active;
    }
  }
  syncMinimalModeButton();
  if (active && !MINIMAL_ALLOWED_VIEWS.has(state.view)) {
    setView("chat");
  }
}

function setView(viewName) {
  if (state.minimalMode && !MINIMAL_ALLOWED_VIEWS.has(viewName)) {
    viewName = "chat";
  }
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
  $("view-title").hidden = viewName === "chat";
  if ($("chat-mode-switcher")) {
    $("chat-mode-switcher").hidden = viewName !== "chat";
  }
  if ($("topbar-chat-controls")) {
    $("topbar-chat-controls").hidden = viewName !== "chat";
  }
  if ($("btn-artifacts-drawer")) {
    $("btn-artifacts-drawer").hidden = viewName !== "chat";
  }
  if ($("chat-overflow-wrap")) {
    $("chat-overflow-wrap").hidden = viewName !== "chat";
  }
  if ($("chat-overflow-menu")) {
    $("chat-overflow-menu").hidden = true;
    $("btn-chat-overflow")?.setAttribute("aria-expanded", "false");
  }
  if (viewName !== "chat") {
    closeChatDrawers();
  }
  closeDrawer();

  if (viewName === "images") refreshImagesView();
  if (viewName === "videos") refreshVideosView();
  if (viewName === "audio") refreshAudioView();
  if (viewName === "models") refreshModelsView();
  if (viewName === "agents") refreshAgentsView();
  if (viewName === "hardware") refreshHardwareView();
  if (viewName === "settings") {
    refreshEngineDiagnostics();
    refreshAudioConfig();
  }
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
  for (const id of ["img-advanced-details", "video-advanced-details", "audio-advanced-details"]) {
    const details = $(id);
    if (details instanceof HTMLDetailsElement) {
      details.open = false;
    }
  }

  // Android virtual keyboard handling via visualViewport
  const viewport = window.visualViewport;
  if (viewport) {
    const baseHeight = window.innerHeight;
    const onResize = () => {
      const ratio = viewport.height / Math.max(1, baseHeight);
      const keyboardOpen = window.innerWidth < 768 && ratio < 0.78;
      $("app").classList.toggle("keyboard-open", keyboardOpen);
    };
    viewport.addEventListener("resize", onResize, { passive: true });
  }
}

function isEditableTarget(target) {
  if (!target || !(target instanceof Element)) return false;
  const tag = (target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return true;
  if (target.isContentEditable) return true;
  return Boolean(target.closest("[contenteditable='true'], [contenteditable='']"));
}

function isAltGrEvent(e) {
  if (typeof e.getModifierState === "function" && e.getModifierState("AltGraph")) {
    return true;
  }
  // On Windows/X11, AltGr can surface as Ctrl+Alt producing a non-ASCII character (e.g. Polish ć/ą/ę/ł)
  if (e.ctrlKey && e.altKey && !e.metaKey && !e.shiftKey && e.key && e.key.length === 1) {
    if (!/^[a-zA-Z0-9/\\[\];',.`\-=]$/.test(e.key)) return true;
  }
  return false;
}

function normalizeKeyCombo(e) {
  if (e.isComposing || e.key === "Process" || isAltGrEvent(e)) return null;
  if (["Control", "Shift", "Alt", "Meta", "AltGraph", "Dead"].includes(e.key)) return null;
  const parts = [];
  if (e.ctrlKey || e.metaKey) parts.push("Ctrl");
  if (e.altKey) parts.push("Alt");
  if (e.shiftKey) parts.push("Shift");
  let key = e.key;
  const hasPrimaryMod = e.ctrlKey || e.metaKey || e.altKey;
  if (hasPrimaryMod && typeof e.code === "string") {
    if (/^Digit[0-9]$/.test(e.code)) {
      key = e.code.slice(5);
    } else if (/^Key[A-Z]$/.test(e.code)) {
      key = e.code.slice(3);
    } else if (e.code === "Slash") {
      key = "/";
    }
  }
  if (key === " ") key = "Space";
  else if (key.length === 1) key = key.toUpperCase();
  parts.push(key);
  return parts.join("+");
}

function isValidRecordedShortcut(combo) {
  if (!combo) return false;
  const parts = combo.split("+");
  const key = parts[parts.length - 1];
  const hasCtrlOrAlt = parts.includes("Ctrl") || parts.includes("Alt");
  if (hasCtrlOrAlt) return true;
  return /^F([1-9]|1[0-2])$/.test(key);
}

function syncShortcutTooltips() {
  for (const [actionId, viewName] of Object.entries(SHORTCUT_VIEW_MAP)) {
    const key = state.shortcuts[actionId] || DEFAULT_SHORTCUTS[actionId];
    const navBtn = document.querySelector(`.nav-item[data-view="${viewName}"]`);
    if (navBtn) {
      const label = i18n.t(`nav.${viewName}`);
      navBtn.title = `${label} (${key})`;
    }
  }
  const newChatBtn = $("btn-new-chat");
  if (newChatBtn) {
    const key = state.shortcuts.new_chat || DEFAULT_SHORTCUTS.new_chat;
    newChatBtn.title = `${i18n.t("settings.shortcut_new_chat")} (${key})`;
  }
  const collapseBtn = $("btn-collapse-sidebar");
  if (collapseBtn) {
    const key = state.shortcuts.toggle_sidebar || DEFAULT_SHORTCUTS.toggle_sidebar;
    collapseBtn.title = `${i18n.t("settings.shortcut_sidebar")} (${key})`;
  }
  const helpBtn = $("btn-shortcuts-help");
  if (helpBtn) {
    const key = state.shortcuts.open_help || DEFAULT_SHORTCUTS.open_help;
    helpBtn.title = `${i18n.t("settings.shortcut_open_help")} (${key})`;
  }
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
  syncShortcutTooltips();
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
      else if (state.activeVideoJobId) $("btn-video-cancel").click();
      else if (state.activeAudioJobId) $("btn-audio-cancel").click();
      break;
    case "toggle_sidebar":
      $("app").classList.toggle("sidebar-collapsed");
      break;
    case "view_chat": setView("chat"); break;
    case "view_images": setView("images"); break;
    case "view_videos": setView("videos"); break;
    case "view_audio": setView("audio"); break;
    case "view_models": setView("models"); break;
    case "view_agents": setView("agents"); break;
    case "view_hardware": setView("hardware"); break;
    case "view_settings": setView("settings"); break;
    case "generate_image":
      if (state.view === "images") $("image-form").requestSubmit();
      else if (state.view === "videos") $("video-form").requestSubmit();
      else if (state.view === "audio") $("audio-form").requestSubmit();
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
      if (!isValidRecordedShortcut(combo)) {
        toast(i18n.t("settings.shortcuts_invalid_modifier"), "error");
        return;
      }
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
      else if (!$("chat-model-drawer").hidden) {
        closeChatDrawers();
      } else closeDrawer();
      return;
    }

    const inEditable = isEditableTarget(e.target) || isEditableTarget(document.activeElement);

    if (!inEditable && e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      openShortcutsModal();
      return;
    }

    const combo = normalizeKeyCombo(e);
    if (!combo) return;

    // Never hijack typing inside inputs/textareas/selects/contenteditable.
    // Only allow explicit studio submit (Ctrl+Enter) and stop_gen (when active) while editing.
    const editableAllowed = new Set(["generate_image", "stop_gen"]);

    for (const item of SHORTCUT_META) {
      const bound = state.shortcuts[item.id] || DEFAULT_SHORTCUTS[item.id];
      if (bound !== combo) continue;
      if (inEditable) {
        if (!editableAllowed.has(item.id)) return;
        if (!e.ctrlKey && !e.metaKey && !e.altKey) return;
        if (
          item.id === "stop_gen" &&
          !state.activeTextJobId &&
          !state.activeAgentRunId &&
          !state.activeImageJobId &&
          !state.activeVideoJobId &&
          !state.activeAudioJobId
        ) {
          return;
        }
      }
      if (
        item.id === "generate_image" &&
        state.view !== "images" &&
        state.view !== "videos" &&
        state.view !== "audio"
      ) {
        continue;
      }
      e.preventDefault();
      runShortcutAction(item.id);
      return;
    }
  });
}

/* ---------- VRAM Status Pill & Indicators ---------- */

function renderVramPill(vram) {
  if (!vram) return;
  const prevLoadedModel = state.vram?.text_loaded_model || null;
  const prevOwner = state.vram?.owner || null;
  state.vram = vram;
  const pill = $("vram-pill");
  const dot = $("vram-owner-dot");
  const text = $("vram-pill-text");
  const badge = $("vram-switch-badge");

  let dotClass = "dot dot-idle";
  let label = i18n.t("vram.gpu_idle");
  let shortLabel = i18n.t("vram.gpu_idle");
  let badgeClass = "badge badge-idle";
  let badgeText = i18n.t("vram.badge_idle");

  if (vram.state === "switching") {
    dotClass = "dot dot-switching";
    label = i18n.t("vram.switching", { target: vram.switching_to || "GPU" });
    shortLabel = label;
    badgeClass = "badge badge-switching";
    badgeText = i18n.t("vram.badge_switching", {
      from: vram.switching_from || "",
      to: vram.switching_to || "",
    });
  } else if (vram.state === "unloading") {
    dotClass = "dot dot-switching";
    label = i18n.t("vram.unloading");
    shortLabel = label;
    badgeClass = "badge badge-switching";
    badgeText = i18n.t("vram.badge_unloading");
  } else if (vram.owner === "image" && (vram.state === "active" || vram.image_loaded_model)) {
    dotClass = "dot dot-image";
    label = vram.state === "active" ? i18n.t("vram.gpu_image_active") : i18n.t("vram.gpu_image_warm");
    shortLabel = "IMG";
    badgeClass = "badge badge-active";
    badgeText =
      vram.idle_unload_remaining_seconds != null
        ? i18n.t("vram.badge_image_warm", { sec: Math.ceil(vram.idle_unload_remaining_seconds) })
        : i18n.t("vram.badge_image_active");
  } else if (vram.owner === "video") {
    dotClass = "dot dot-video";
    label = vram.state === "active" ? i18n.t("vram.gpu_video_active") : i18n.t("vram.gpu_video_warm");
    shortLabel = "VID";
    badgeClass = "badge badge-active";
    badgeText =
      vram.idle_unload_remaining_seconds != null
        ? i18n.t("vram.badge_video_warm", { sec: Math.ceil(vram.idle_unload_remaining_seconds) })
        : i18n.t("vram.badge_video_active");
  } else if (vram.owner === "audio") {
    dotClass = "dot dot-audio";
    label = vram.state === "active" ? i18n.t("vram.gpu_audio_active") : i18n.t("vram.gpu_audio_warm");
    shortLabel = "AUD";
    badgeClass = "badge badge-active";
    badgeText =
      vram.idle_unload_remaining_seconds != null
        ? i18n.t("vram.badge_audio_warm", { sec: Math.ceil(vram.idle_unload_remaining_seconds) })
        : i18n.t("vram.badge_audio_active");
  } else if (vram.owner === "text") {
    dotClass = "dot dot-text";
    label = i18n.t("vram.gpu_llm");
    shortLabel = "LLM";
    badgeClass = "badge badge-idle";
    badgeText = i18n.t("vram.badge_llm");
  }

  const primary = vram.nvidia_devices?.[0];
  let compactText = shortLabel;
  if (primary && vram.state !== "switching" && vram.state !== "unloading") {
    const usedGiB = (primary.used_bytes / 1024 ** 3).toFixed(1);
    const totalGiB = (primary.total_bytes / 1024 ** 3).toFixed(1);
    label = `${label} · ${usedGiB}/${totalGiB}G`;
    compactText = `${usedGiB}/${totalGiB}G`;
  }

  dot.className = dotClass;
  text.textContent = compactText;
  if (pill) {
    const modelNote = vram.active_model ? ` (${vram.active_model})` : "";
    const waiting = vram.waiting_workloads?.join(" → ");
    pill.title = label + modelNote + (waiting ? " · " + i18n.t("chat.gpu_queue") + " " + waiting : "");
  }
  if (badge) {
    badge.className = badgeClass;
    badge.textContent = badgeText;
  }
  const videoBadge = $("video-vram-badge");
  if (videoBadge) {
    videoBadge.className = badgeClass;
    videoBadge.textContent = badgeText;
  }
  const audioBadge = $("audio-vram-badge");
  if (audioBadge) {
    audioBadge.className = badgeClass;
    audioBadge.textContent = badgeText;
  }

  if (state.view === "hardware") {
    renderHardwareVramDetail();
  }
  if (
    state.view === "models" &&
    (prevLoadedModel !== (vram.text_loaded_model || null) || prevOwner !== (vram.owner || null))
  ) {
    refreshModelsView();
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

function escapeHtml(raw) {
  return String(raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInlineMarkdown(text) {
  let out = escapeHtml(text);
  const codeSlots = [];
  out = out.replace(/`([^`\n]+)`/g, (_m, code) => {
    const idx = codeSlots.push(`<code class="md-inline-code">${code}</code>`) - 1;
    return `\u0000CODE${idx}\u0000`;
  });
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  out = out.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?;:]|$)/g, "$1<em>$2</em>");
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codeSlots[Number(idx)] || "");
  return out;
}

function buildCodeBlockNode(langRaw, codeText) {
  const lang = (langRaw || "").trim().split(/\s+/)[0].toLowerCase();
  const trimmedCode = String(codeText || "").trim();
  const isHtmlLang = lang === "html" || lang === "htm" || lang === "xhtml";
  const isSvgLang = lang === "svg" || lang === "xml+svg";
  const looksHtml = /^<!doctype\s+html\b|^<html[\s>]/i.test(trimmedCode);
  const looksSvg = /^<svg[\s>]/i.test(trimmedCode);
  const effectiveLang = lang || (looksSvg ? "svg" : looksHtml ? "html" : "");
  const label = effectiveLang ? effectiveLang.toUpperCase() : "CODE";
  const canPreview = isHtmlLang || isSvgLang || looksHtml || looksSvg;

  const wrap = el("div", { class: "md-code-block", "data-lang": effectiveLang });
  const copyBtn = el(
    "button",
    {
      type: "button",
      class: "md-code-btn",
      title: "Copy code",
      "data-code-action": "copy",
    },
    [
      svgIcon(["M9 9h11v11H9z", "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"], 12),
      el("span", { class: "md-code-btn-label", text: "Copy" }),
    ]
  );
  const saveArtBtn = el(
    "button",
    {
      type: "button",
      class: "md-code-btn",
      title: i18n.t("artifacts.save_code_title"),
      "data-code-action": "save-artifact",
    },
    [
      svgIcon(["M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z", "M14 2v6h6"], 12),
      el("span", { class: "md-code-btn-label", text: i18n.t("artifacts.save_short") }),
    ]
  );
  const actions = [saveArtBtn, copyBtn];
  if (canPreview) {
    const previewBtn = el(
      "button",
      {
        type: "button",
        class: "md-code-btn",
        title: "Toggle sandboxed HTML/SVG preview",
        "data-code-action": "preview",
        "aria-pressed": "false",
      },
      [
        svgIcon(["M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z", "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"], 12),
        el("span", { class: "md-code-btn-label", text: "Preview" }),
      ]
    );
    actions.unshift(previewBtn);
  }
  const header = el("div", { class: "md-code-header" }, [
    el("span", { class: "md-code-lang", text: label }),
    el("div", { class: "md-code-actions" }, actions),
  ]);
  const pre = el("pre", { class: "md-code-pre" }, [el("code", { text: codeText })]);
  wrap.append(header, pre);
  return wrap;
}

function appendMarkdownProse(frag, prose) {
  const lines = prose.split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const hMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (hMatch) {
      const h = document.createElement(`h${hMatch[1].length}`);
      h.innerHTML = renderInlineMarkdown(hMatch[2].trim());
      frag.append(h);
      i += 1;
      continue;
    }
    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      const splitRow = (r) =>
        r
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => c.trim());
      const headers = splitRow(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(splitRow(lines[i]));
        i += 1;
      }
      const table = el("table", { class: "md-table" });
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const h of headers) {
        const th = document.createElement("th");
        th.innerHTML = renderInlineMarkdown(h);
        htr.append(th);
      }
      thead.append(htr);
      table.append(thead);
      const tbody = document.createElement("tbody");
      for (const row of bodyRows) {
        const tr = document.createElement("tr");
        for (let c = 0; c < headers.length; c += 1) {
          const td = document.createElement("td");
          td.innerHTML = renderInlineMarkdown(row[c] ?? "");
          tr.append(td);
        }
        tbody.append(tr);
      }
      table.append(tbody);
      frag.append(el("div", { class: "md-table-wrap" }, [table]));
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      const qLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        qLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i += 1;
      }
      const bq = document.createElement("blockquote");
      bq.innerHTML = qLines.map((l) => renderInlineMarkdown(l)).join("<br>");
      frag.append(bq);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const ul = document.createElement("ul");
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        const li = document.createElement("li");
        li.innerHTML = renderInlineMarkdown(lines[i].replace(/^\s*[-*+]\s+/, ""));
        ul.append(li);
        i += 1;
      }
      frag.append(ul);
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const ol = document.createElement("ol");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = document.createElement("li");
        li.innerHTML = renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ""));
        ol.append(li);
        i += 1;
      }
      frag.append(ol);
      continue;
    }
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^#{1,4}\s+/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      pLines.push(lines[i]);
      i += 1;
    }
    if (!pLines.length) {
      i += 1;
      continue;
    }
    const p = document.createElement("p");
    p.innerHTML = pLines.map((l) => renderInlineMarkdown(l)).join("<br>");
    frag.append(p);
  }
}

const ARTIFACT_MARKER_RE =
  /\[\[artifact:([a-zA-Z0-9_-]+)\|([^|\]]+)\|v(\d+)\|(\d+)\|\+(\d+)\|-(\d+)\]\]/g;

function escapeHtmlAttr(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function highlightArtifactLine(line, lang) {
  const escaped = escapeHtmlAttr(line);
  const lowLang = String(lang || "").toLowerCase();
  if (lowLang === "html" || lowLang === "xml") {
    return escaped.replace(/(&lt;\/?[a-zA-Z0-9_-]+(?:\s[^&]*?)?\/?&gt;)/g, '<span class="art-tok-tag">$1</span>');
  }
  const tokenRe =
    /(\/\/.*$|#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b(?:async|await|break|case|catch|class|const|continue|def|default|elif|else|enum|export|false|fn|for|from|function|if|impl|import|in|let|match|mut|new|None|null|pub|return|self|static|struct|switch|throw|trait|true|try|type|undefined|use|var|void|while|yield)\b|\b\d+(?:\.\d+)?\b)/g;
  return escaped.replace(tokenRe, (tok) => {
    if (tok.startsWith("//") || tok.startsWith("#")) return `<span class="art-tok-com">${tok}</span>`;
    if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith("`")) {
      return `<span class="art-tok-str">${tok}</span>`;
    }
    if (/^\d/.test(tok)) return `<span class="art-tok-num">${tok}</span>`;
    return `<span class="art-tok-kw">${tok}</span>`;
  });
}

function insertArtifactReference(filename) {
  const input = $("chat-input");
  if (!input || !filename) return;
  const tag = `@artifact:${filename} `;
  const cur = input.value || "";
  const sep = cur && !cur.endsWith(" ") && !cur.endsWith("\n") ? " " : "";
  input.value = `${cur}${sep}${tag}`;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.focus();
  toast(i18n.t("artifacts.ref_inserted").replace("{filename}", filename), "info");
}

function downloadArtifactFile(filename, content) {
  const blob = new Blob([content || ""], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.split("/").pop() || "artifact.txt";
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function buildArtifactRefCard({ id, filename, version, lines, added, removed }) {
  const card = el("div", { class: "artifact-ref-card", "data-artifact-id": id });
  const deltaChildren = [
    el("span", { text: `v${version} · ${lines} ${i18n.t("artifacts.lines_unit")}` }),
  ];
  if (Number(added) > 0 || Number(removed) > 0) {
    deltaChildren.push(el("span", { text: " · " }));
    deltaChildren.push(el("span", { class: "artifact-ref-delta-add", text: `+${added}` }));
    deltaChildren.push(el("span", { text: " / " }));
    deltaChildren.push(el("span", { class: "artifact-ref-delta-del", text: `-${removed}` }));
  }
  const info = el("div", { class: "artifact-ref-info", role: "button", tabindex: "0" }, [
    el("span", { text: "📄", "aria-hidden": "true" }),
    el("span", { class: "artifact-ref-name", text: filename }),
    el("span", { class: "artifact-ref-meta" }, deltaChildren),
  ]);
  info.addEventListener("click", () => openArtifactDrawer(id, Number(version)));
  info.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      openArtifactDrawer(id, Number(version));
    }
  });

  const openBtn = el("button", { class: "btn btn-xs btn-primary", type: "button", text: i18n.t("artifacts.open") });
  openBtn.addEventListener("click", () => openArtifactDrawer(id, Number(version)));

  const copyBtn = el("button", { class: "btn btn-xs btn-ghost", type: "button", text: i18n.t("artifacts.copy") });
  copyBtn.addEventListener("click", async () => {
    if (!state.activeConvId) return;
    try {
      let text = null;
      if (state.activeArtifactDetail && state.activeArtifactDetail.id === id) {
        const verObj = (state.activeArtifactDetail.versions || []).find(
          (v) => v.version === Number(version)
        );
        text = verObj ? verObj.content : state.activeArtifactDetail.content;
      }
      if (text == null) {
        const detail = await api.getArtifact(state.activeConvId, id);
        text = detail.content || "";
      }
      const ok = await copyTextToClipboard(text || "");
      toast(ok ? i18n.t("artifacts.copied") : i18n.t("chat.copy_failed"), ok ? "success" : "error");
    } catch (err) {
      toast(err?.message || i18n.t("chat.copy_failed"), "error");
    }
  });

  const dlBtn = el("button", { class: "btn btn-xs btn-ghost", type: "button", text: i18n.t("artifacts.download") });
  dlBtn.addEventListener("click", async () => {
    if (!state.activeConvId) return;
    try {
      const detail = await api.getArtifact(state.activeConvId, id);
      downloadArtifactFile(detail.filename, detail.content);
    } catch (err) {
      toast(err?.message || "Download failed", "error");
    }
  });

  const refBtn = el("button", { class: "btn btn-xs btn-ghost", type: "button", text: "@ref", title: `@artifact:${filename}` });
  refBtn.addEventListener("click", () => insertArtifactReference(filename));

  card.append(info, el("div", { class: "artifact-ref-actions" }, [openBtn, copyBtn, dlBtn, refBtn]));
  return card;
}

const RAW_ARTIFACT_TAG_RE =
  /<(artifact_create|artifact_patch|artifact)\b([^>]*)>([\s\S]*?)(?:<\/\1>|$)/gi;

function parseRawArtifactTagLabel(tagName, rawAttrs) {
  const attrs = {};
  const attrRe = /([a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
  let m;
  while ((m = attrRe.exec(rawAttrs || "")) !== null) {
    attrs[m[1].toLowerCase()] = (m[2] ?? m[3] ?? "").trim();
  }
  const typeRaw = (attrs.type || "").toLowerCase();
  const mimeMap = {
    "text/html": "html",
    "application/vnd.ant.html": "html",
    "application/python": "python",
    "text/python": "python",
    "text/x-python": "python",
    "text/rust": "rust",
    "application/rust": "rust",
    "text/javascript": "javascript",
    "application/javascript": "javascript",
    "text/typescript": "typescript",
    "text/css": "css",
    "application/json": "json",
    "image/svg+xml": "svg",
    "text/markdown": "markdown",
  };
  const lang = attrs.language || attrs.lang || mimeMap[typeRaw] || "";
  const title = attrs.filename || attrs.identifier || attrs.title || attrs.id || "";
  if (lang && title) return `${lang} · ${title}`;
  return lang || title || (tagName.toLowerCase() === "artifact_patch" ? "diff" : "code");
}

function appendProseWithArtifacts(frag, prose) {
  if (!prose) return;
  // Safely isolate any raw/streaming <artifact>, <artifact_create>, or <artifact_patch> tags
  // into escaped code blocks so raw HTML/scripts inside them are never injected into the DOM.
  RAW_ARTIFACT_TAG_RE.lastIndex = 0;
  let rawLast = 0;
  let rawMatch;
  const renderSegment = (segment) => {
    if (!segment) return;
    ARTIFACT_MARKER_RE.lastIndex = 0;
    let last = 0;
    let m;
    while ((m = ARTIFACT_MARKER_RE.exec(segment)) !== null) {
      if (m.index > last) {
        appendMarkdownProse(frag, segment.slice(last, m.index));
      }
      frag.append(
        buildArtifactRefCard({
          id: m[1],
          filename: m[2],
          version: Number(m[3]),
          lines: Number(m[4]),
          added: Number(m[5]),
          removed: Number(m[6]),
        })
      );
      last = ARTIFACT_MARKER_RE.lastIndex;
    }
    if (last < segment.length) {
      appendMarkdownProse(frag, segment.slice(last));
    }
  };

  while ((rawMatch = RAW_ARTIFACT_TAG_RE.exec(prose)) !== null) {
    if (rawMatch.index > rawLast) {
      renderSegment(prose.slice(rawLast, rawMatch.index));
    }
    const label = parseRawArtifactTagLabel(rawMatch[1], rawMatch[2]);
    const body = (rawMatch[3] || "").replace(/^\r?\n/, "").replace(/\r?\n$/, "");
    frag.append(buildCodeBlockNode(label, body));
    rawLast = RAW_ARTIFACT_TAG_RE.lastIndex;
  }
  if (rawLast < prose.length) {
    renderSegment(prose.slice(rawLast));
  }
}

function renderMarkdownInto(container, rawText) {
  container.textContent = "";
  const text = String(rawText || "");
  if (!text) return;
  const frag = document.createDocumentFragment();
  const fenceRe = /```([^\r\n]*)\r?\n([\s\S]*?)(?:\r?\n?```|$)/g;
  let lastIdx = 0;
  let match;
  while ((match = fenceRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      appendProseWithArtifacts(frag, text.slice(lastIdx, match.index));
    }
    frag.append(buildCodeBlockNode(match[1], match[2].replace(/\r?\n$/, "")));
    lastIdx = fenceRe.lastIndex;
  }
  if (lastIdx < text.length) {
    appendProseWithArtifacts(frag, text.slice(lastIdx));
  }
  container.append(frag);
}

function renderArtifactsBadge() {
  const badge = $("artifacts-count-badge");
  const list = Array.isArray(state.activeArtifacts) ? state.activeArtifacts : [];
  if (badge) {
    badge.textContent = String(list.length);
    badge.hidden = list.length === 0;
  }
}

function renderArtifactDetailView(detail, selectedVersion = null) {
  state.activeArtifactDetail = detail;
  const emptyEl = $("artifacts-empty-state");
  const bodyEl = $("artifacts-viewer-body");
  if (!detail) {
    if (emptyEl) emptyEl.hidden = false;
    if (bodyEl) bodyEl.hidden = true;
    return;
  }
  if (emptyEl) emptyEl.hidden = true;
  if (bodyEl) bodyEl.hidden = false;

  const verSel = $("artifact-version-select");
  const versions = Array.isArray(detail.versions) && detail.versions.length
    ? detail.versions
    : [{ version: detail.version, content: detail.content, line_count: detail.line_count, added_lines: detail.added_lines, removed_lines: detail.removed_lines, summary: "" }];
  const chosenVerNum = selectedVersion || detail.version;
  const chosen = versions.find((v) => v.version === chosenVerNum) || versions[versions.length - 1];
  state.activeArtifactVersion = chosen.version;

  if (verSel) {
    verSel.textContent = "";
    for (const v of [...versions].reverse()) {
      const delta = v.added_lines || v.removed_lines ? ` (+${v.added_lines}/-${v.removed_lines})` : "";
      const opt = el("option", { value: String(v.version), text: `v${v.version}${delta}` });
      if (v.version === chosen.version) opt.selected = true;
      verSel.append(opt);
    }
  }
  const metaBadge = $("artifact-meta-badge");
  if (metaBadge) {
    metaBadge.textContent = `${detail.language} · ${chosen.line_count} ${i18n.t("artifacts.lines_unit")}`;
  }
  const insertBtn = $("btn-artifact-insert-ref");
  if (insertBtn) {
    insertBtn.textContent = i18n.t("artifacts.insert_ref_full").replace("{filename}", detail.filename);
  }
  const codeEl = $("artifact-code-view")?.querySelector("code");
  if (codeEl) {
    const srcLines = String(chosen.content || "").split("\n");
    codeEl.innerHTML = srcLines
      .map(
        (ln, i) =>
          `<div class="art-line"><span class="art-ln">${i + 1}</span><span class="art-src">${highlightArtifactLine(ln, detail.language)}</span></div>`
      )
      .join("");
  }
}

function renderArtifactsTabList() {
  const tabs = $("artifacts-tab-list");
  if (!tabs) return;
  tabs.textContent = "";
  const list = Array.isArray(state.activeArtifacts) ? state.activeArtifacts : [];
  for (const art of list) {
    const btn = el("button", {
      type: "button",
      role: "tab",
      class: `artifact-tab-btn${state.activeArtifactId === art.id ? " active" : ""}`,
      text: `${art.filename} (v${art.version})`,
    });
    btn.addEventListener("click", () => selectArtifactInDrawer(art.id));
    tabs.append(btn);
  }
}

async function selectArtifactInDrawer(artifactId, targetVersion = null) {
  if (!state.activeConvId || !artifactId) {
    renderArtifactDetailView(null);
    return;
  }
  state.activeArtifactId = artifactId;
  renderArtifactsTabList();
  try {
    const detail = await api.getArtifact(state.activeConvId, artifactId);
    renderArtifactDetailView(detail, targetVersion);
  } catch (err) {
    toast(err?.message || "Failed to load artifact", "error");
  }
}

async function refreshConversationArtifacts(convId = state.activeConvId, { skipSelect = false } = {}) {
  if (!convId) {
    state.activeArtifacts = [];
    state.activeArtifactId = null;
    renderArtifactsBadge();
    renderArtifactsTabList();
    renderArtifactDetailView(null);
    return [];
  }
  try {
    const list = await api.listArtifacts(convId);
    if (convId !== state.activeConvId) return list;
    state.activeArtifacts = Array.isArray(list) ? list : [];
    renderArtifactsBadge();
    renderArtifactsTabList();
    const drawerOpen = $("artifacts-drawer") && !$("artifacts-drawer").hidden;
    if (drawerOpen && !skipSelect) {
      if (!state.activeArtifacts.length) {
        state.activeArtifactId = null;
        renderArtifactDetailView(null);
      } else {
        const current =
          state.activeArtifacts.find((a) => a.id === state.activeArtifactId) ||
          state.activeArtifacts[0];
        await selectArtifactInDrawer(current.id);
      }
    }
    return state.activeArtifacts;
  } catch {
    state.activeArtifacts = [];
    state.activeArtifactId = null;
    renderArtifactsBadge();
    renderArtifactsTabList();
    renderArtifactDetailView(null);
    return [];
  }
}

async function openArtifactDrawer(artifactId = null, targetVersion = null) {
  const drawer = $("artifacts-drawer");
  const trigger = $("btn-artifacts-drawer");
  if (!drawer) return;
  drawer.hidden = false;
  if (trigger) trigger.setAttribute("aria-expanded", "true");
  await refreshConversationArtifacts(state.activeConvId, { skipSelect: true });
  if (artifactId) {
    await selectArtifactInDrawer(artifactId, targetVersion);
  } else if (state.activeArtifacts?.length) {
    const pick =
      state.activeArtifacts.find((a) => a.id === state.activeArtifactId) ||
      state.activeArtifacts[0];
    await selectArtifactInDrawer(pick.id);
  } else {
    renderArtifactDetailView(null);
  }
}

function closeArtifactDrawer() {
  const drawer = $("artifacts-drawer");
  const trigger = $("btn-artifacts-drawer");
  if (drawer) drawer.hidden = true;
  if (trigger) trigger.setAttribute("aria-expanded", "false");
}

function parseModelBadgeChips(modelName) {
  if (!modelName) return [];
  const cleaned = String(modelName).replace(/\.gguf$/i, "").replace(/-\d{5}-of-\d{5}$/i, "");
  const parts = cleaned.split(/[-_]+/).filter(Boolean);
  if (parts.length <= 1) return [cleaned];
  const chips = [parts[0]];
  let i = 1;
  while (i < parts.length) {
    if (i + 1 < parts.length && /^\d+(?:\.\d+)?B$/i.test(parts[i]) && /^A\d+(?:\.\d+)?B$/i.test(parts[i + 1])) {
      chips.push(`${parts[i]}-${parts[i + 1]}`);
      i += 2;
      continue;
    }
    if (i + 2 < parts.length && /^I?Q\d$/i.test(parts[i]) && /^K$/i.test(parts[i + 1])) {
      chips.push(`${parts[i]}_${parts[i + 1]}_${parts[i + 2]}`);
      i += 3;
      continue;
    }
    if (i + 1 < parts.length && /^I?Q\d$/i.test(parts[i]) && /^[0-9A-Z]+$/i.test(parts[i + 1])) {
      chips.push(`${parts[i]}_${parts[i + 1]}`);
      i += 2;
      continue;
    }
    chips.push(parts[i]);
    i += 1;
  }
  return chips.slice(0, 6);
}

function estimateTokensApprox(text) {
  const s = String(text || "").trim();
  return s ? Math.max(1, Math.ceil(s.length / 4)) : 0;
}

function formatKTokens(tokens) {
  const n = Number(tokens) || 0;
  return n >= 1000 ? `${(n / 1000).toFixed(2)}K` : String(n);
}

function extractMessageContextOccupancy(stats) {
  if (!stats || typeof stats !== "object") {
    return {
      promptTokens: 0,
      generatedTokens: 0,
      totalInputTokens: 0,
      totalOutputTokens: 0,
      peakContextTokens: 0,
    };
  }
  const cumIn = Number(stats.input_tokens) || 0;
  const cumOut = Number(stats.output_tokens) || 0;
  const ctxUsed = Number(stats.context_used_tokens) || 0;
  const peakCtx = Math.max(Number(stats.peak_context_used_tokens) || 0, ctxUsed);

  let promptTokens = 0;
  let generatedTokens = 0;
  if (Number.isFinite(Number(stats.last_turn_input_tokens)) && stats.last_turn_input_tokens != null) {
    promptTokens = Math.max(0, Math.round(Number(stats.last_turn_input_tokens)));
    if (Number.isFinite(Number(stats.last_turn_output_tokens)) && stats.last_turn_output_tokens != null) {
      generatedTokens = Math.max(0, Math.round(Number(stats.last_turn_output_tokens)));
    } else if (ctxUsed >= promptTokens) {
      generatedTokens = Math.max(0, Math.round(ctxUsed - promptTokens));
    } else {
      generatedTokens = Math.max(0, Math.round(cumOut));
    }
  } else if (ctxUsed > 0 && (cumIn > ctxUsed || cumIn + cumOut > ctxUsed)) {
    // Legacy persisted multi-step agent record where input_tokens/output_tokens are cumulative
    // across steps while context_used_tokens records the actual single-turn window footprint.
    const clampedGen = Math.min(cumOut, ctxUsed);
    promptTokens = Math.max(0, Math.round(ctxUsed - clampedGen));
    generatedTokens = Math.max(0, Math.round(clampedGen));
  } else {
    promptTokens = Math.max(0, Math.round(cumIn));
    generatedTokens = Math.max(0, Math.round(cumOut));
  }

  return {
    promptTokens,
    generatedTokens,
    totalInputTokens: Math.max(0, Math.round(cumIn)),
    totalOutputTokens: Math.max(0, Math.round(cumOut)),
    peakContextTokens: Math.max(0, Math.round(peakCtx)),
  };
}

function estimateAgentContextTokens(snap, finalStats = null) {
  const stats = finalStats || snap?.statistics || null;
  const liveTurn = snap?.live_turn || null;
  const ctx = snap?.context || null;
  const liveStreamText = `${liveTurn?.reasoning_content || ""}${liveTurn?.content_preview || ""}`;
  const liveStreamEst = liveTurn
    ? Math.max(
        Number(liveTurn.output_tokens) || 0,
        estimateTokensApprox(liveStreamText),
        liveTurn.bytes ? Math.ceil(Number(liveTurn.bytes) / 4) : 0
      )
    : 0;

  // 1. Authoritative final / completed single-turn occupancy from GenerationStatistics.
  if (stats && !liveTurn) {
    const extracted = extractMessageContextOccupancy(stats);
    if (extracted.promptTokens > 0 || extracted.generatedTokens > 0) {
      return extracted;
    }
  }

  // 2. Live multi-step agent telemetry: always use THIS single turn's prompt + current turn
  // output (never sum prompt_tokens or output_tokens across previous steps into KV occupancy).
  const totalInputTokens = Math.max(
    0,
    Math.round(
      Number(ctx?.total_input_tokens) ||
        Number(stats?.input_tokens) ||
        Number(snap?._input_tokens) ||
        0
    )
  );
  const totalOutputTokens = Math.max(
    0,
    Math.round(
      (Number(ctx?.total_output_tokens) ||
        Number(stats?.output_tokens) ||
        Number(snap?._output_tokens) ||
        0) + (liveTurn ? liveStreamEst : 0)
    )
  );

  const singleTurnPrompt = liveTurn
    ? Number(ctx?.approx_tokens) || Number(ctx?.prompt_tokens) || 0
    : Number(ctx?.prompt_tokens) || Number(ctx?.approx_tokens) || 0;
  const singleTurnGen = liveTurn ? liveStreamEst : Number(ctx?.output_tokens) || 0;

  const basePrompt =
    estimateTokensApprox(getEffectiveSystemPrompt()) +
    state.activeMessages.reduce((acc, m) => acc + estimateTokensApprox(m.content), 0);

  let promptTokens = singleTurnPrompt > 0 ? singleTurnPrompt : basePrompt;
  let generatedTokens = singleTurnGen;

  // If server reported an exact single-turn used_tokens while idle between turns, align cleanly.
  const singleTurnUsed = !liveTurn
    ? Number(ctx?.used_tokens) || Number(stats?.context_used_tokens) || 0
    : 0;
  if (singleTurnUsed > 0 && promptTokens === 0) {
    promptTokens = Math.max(0, singleTurnUsed - generatedTokens);
  }

  const peakContextTokens = Math.max(
    Number(ctx?.peak_used_tokens) || 0,
    Number(stats?.peak_context_used_tokens) || 0,
    promptTokens + generatedTokens
  );

  return {
    promptTokens: Math.max(0, Math.round(promptTokens)),
    generatedTokens: Math.max(0, Math.round(generatedTokens)),
    totalInputTokens,
    totalOutputTokens,
    peakContextTokens: Math.max(0, Math.round(peakContextTokens)),
  };
}

/**
 * @param {{promptTokens?: number|null, generatedTokens?: number|null, contextLimit?: number|null,
 * totalInputTokens?: number|null, totalOutputTokens?: number|null, peakContextTokens?: number|null,
 * estimated?: boolean}} [values]
 */
function updateContextRing({
  estimated = false,
  promptTokens = null,
  generatedTokens = null,
  contextLimit = null,
  totalInputTokens = null,
  totalOutputTokens = null,
  peakContextTokens = null,
} = {}) {
  const arc = $("ctx-ring-arc");
  const label = $("ctx-ring-label");
  if (!arc || !label) return;
  const modelId = $("chat-model-select")?.value;
  const activeModel = state.textModels.find((m) => m.id === modelId);
  const strataCtx = getStrataActiveContext(activeModel);
  const explicitLimit =
    Number.isFinite(Number(contextLimit)) && Number(contextLimit) >= 512
      ? Number(contextLimit)
      : null;
  const maxCtx = Math.max(
    512,
    explicitLimit ?? strataCtx ?? (Number(state.chatRuntime.context_size) || 8192)
  );
  let promptTok = promptTokens;
  let genTok = generatedTokens;
  let totIn = totalInputTokens;
  let totOut = totalOutputTokens;
  let peakTok = peakContextTokens;
  if (promptTok == null && genTok == null && state.activeAgentRunId && state.activeAgentContext) {
    promptTok = state.activeAgentContext.promptTokens;
    genTok = state.activeAgentContext.generatedTokens;
    totIn = state.activeAgentContext.totalInputTokens ?? null;
    totOut = state.activeAgentContext.totalOutputTokens ?? null;
    peakTok = state.activeAgentContext.peakContextTokens ?? null;
  }
  if (promptTok == null) {
    const sysTok = estimateTokensApprox(getEffectiveSystemPrompt());
    const histTok = state.activeMessages.reduce((acc, m) => acc + estimateTokensApprox(m.content), 0);
    const draftTok =
      estimateTokensApprox($("chat-input")?.value || "") +
      state.pendingAttachments.reduce((acc, a) => acc + estimateTokensApprox(a.text || ""), 0);
    estimated = true;
    promptTok = draftTok > 0 ? sysTok + histTok + draftTok : state.lastTurnPromptTokens || sysTok + histTok;
  } else {
    state.lastTurnPromptTokens = promptTok;
  }
  if (genTok == null) {
    genTok = state.lastTurnGenTokens || 0;
    estimated ||= genTok > 0 && state.lastTurnGeneratedEstimate;
  } else {
    state.lastTurnGenTokens = genTok;
    state.lastTurnGeneratedEstimate = estimated;
  }
  if (totIn == null) {
    totIn = state.lastTurnProcessedInput || 0;
  } else {
    state.lastTurnProcessedInput = totIn;
  }
  if (totOut == null) {
    totOut = state.lastTurnProcessedOutput || 0;
  } else {
    state.lastTurnProcessedOutput = totOut;
  }
  if (peakTok == null) {
    peakTok = state.lastTurnPeakContext || 0;
  } else {
    state.lastTurnPeakContext = peakTok;
  }

  const used = Math.max(0, promptTok + genTok);
  const pct = Math.min(100, Math.round((used / maxCtx) * 100));
  const rem = Math.max(0, maxCtx - used);
  const circ = 56.55;
  arc.setAttribute("stroke-dashoffset", String((circ * (1 - pct / 100)).toFixed(2)));
  const prefix = estimated ? "~" : "";
  label.textContent = prefix + String(pct) + "%";
  const ringBtn = $("ctx-ring-btn");
  if (ringBtn) {
    const modelPrefix = activeModel ? `${activeModel.name} · ` : "";
    const processedSuffix =
      totIn > promptTok ? ` · Total processed: ${formatKTokens(totIn)} in` : "";
    ringBtn.title = `${modelPrefix}Context: ${prefix}${used} / ${maxCtx} tok (${prefix}${pct}%) — Prompt ${prefix}${promptTok}, Generated ${prefix}${genTok}${processedSuffix}`;
  }
  if ($("ctx-pop-title")) $("ctx-pop-title").textContent = prefix + `Context · ${formatKTokens(used)} / ${formatKTokens(maxCtx)}`;
  if ($("ctx-pop-pct")) $("ctx-pop-pct").textContent = `${prefix}${pct}% used`;
  if ($("ctx-pop-bar-fill")) $("ctx-pop-bar-fill").style.width = `${prefix}${pct}%`;
  if ($("ctx-pop-rem")) $("ctx-pop-rem").textContent = `${prefix}${formatKTokens(rem)} remaining`;
  if ($("ctx-pop-prompt")) $("ctx-pop-prompt").textContent = `${prefix}${promptTok} tok`;
  if ($("ctx-pop-gen")) $("ctx-pop-gen").textContent = `${prefix}${genTok} tok`;
  if ($("ctx-pop-total")) $("ctx-pop-total").textContent = `${prefix}${used} tok`;

  const peakRow = $("ctx-pop-peak-row");
  const peakEl = $("ctx-pop-peak");
  if (peakRow && peakEl) {
    const showPeak = peakTok > used;
    peakRow.hidden = !showPeak;
    if (showPeak) peakEl.textContent = `${formatKTokens(peakTok)} tok`;
  }
  const procRow = $("ctx-pop-processed-row");
  const procEl = $("ctx-pop-processed");
  if (procRow && procEl) {
    const showProcessed = totIn > promptTok || totOut > genTok;
    procRow.hidden = !showProcessed;
    if (showProcessed) {
      procEl.textContent = `${formatKTokens(totIn)} in · ${formatKTokens(totOut)} out`;
    }
  }
}

function buildMessageElement(msg, index = -1, allMessages = []) {
  const roleClass = msg.role === "user" ? "message-user" : "message-assistant";
  const wrap = el("article", {
    class: `message ${roleClass}`,
    "data-msg-id": msg.id || "",
    "data-role": msg.role,
  });

  const parsedMsg =
    msg.role === "assistant"
      ? splitInlineThinkTags(msg.content || "", msg.reasoning_content || "")
      : { content: msg.content || "", reasoning: "" };

  if (msg.role === "assistant") {
    const reasoningDetails = el("details", { class: "reasoning-block" }, [
      el("summary", { text: "Reasoning" }),
      el("div", { class: "reasoning-content", text: parsedMsg.reasoning }),
    ]);
    reasoningDetails.hidden = !parsedMsg.reasoning;
    wrap.append(reasoningDetails);
  }

  const bubble = el("div", { class: "message-bubble" });
  if (msg.role === "assistant") {
    renderMarkdownInto(bubble, parsedMsg.content);
  } else {
    if (Array.isArray(msg.images) && msg.images.length) {
      const attWrap = el("div", { class: "message-attachments" });
      for (const dataUrl of msg.images) {
        const img = el("img", {
          class: "message-attachment-thumb",
          src: dataUrl,
          alt: "Załączony obraz",
          loading: "lazy",
        });
        img.addEventListener("click", () => openLightbox({ url: dataUrl, prompt: "Załączony obraz" }));
        attWrap.append(img);
      }
      bubble.append(attWrap);
    }
    if (parsedMsg.content) {
      bubble.append(el("div", { text: parsedMsg.content }));
    }
  }
  wrap.append(bubble);

  const footer = el("div", { class: "message-footer" });
  if (msg.role === "assistant") {
    const badgeStrip = el("div", { class: "message-badge-strip" });
    const chips = parseModelBadgeChips(msg.model_name);
    chips.forEach((chip, cIdx) => {
      badgeStrip.append(
        el("span", {
          class: `model-tag-chip${cIdx === 0 ? " model-tag-chip-primary" : ""}`,
          text: chip,
        })
      );
    });
    if (chips.length) footer.append(badgeStrip);
  }

  const meta = el("div", { class: "message-meta" });
  if (msg.role === "user") {
    const tok = estimateTokensApprox(msg.content);
    meta.append(makeMetricPill("tokens", `~${tok} tokens`));
  } else {
    updateMessageMeta(meta, msg.statistics || msg, "");
  }

  const makeActionBtn = (label, title, iconPaths, onClick, extraClass = "") =>
    el(
      "button",
      {
        type: "button",
        class: `msg-action-btn${extraClass ? ` ${extraClass}` : ""}`,
        title,
        onclick: onClick,
      },
      [svgIcon(iconPaths, 12), el("span", { text: label })]
    );

  const actions = el("div", { class: "message-actions-row" });
  actions.append(
    makeActionBtn(
      "Copy",
      "Copy message",
      ["M9 9h11v11H9z", "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"],
      async (ev) => {
        const btn = ev.currentTarget;
        const errText = wrap.querySelector(".message-error-text")?.textContent?.trim() || "";
        const raw = typeof msg.content === "string" ? msg.content : "";
        const isPlaceholder = !raw.trim() || raw.trim() === "…";
        const bubbleText = wrap.querySelector(".message-bubble")?.textContent?.trim() || "";
        const textToCopy = !isPlaceholder
          ? raw
          : errText || (bubbleText && bubbleText !== "…" ? bubbleText : raw);
        const ok = await copyTextToClipboard(textToCopy);
        const lbl = btn?.querySelector("span");
        if (ok && lbl) {
          lbl.textContent = "Copied";
          setTimeout(() => {
            lbl.textContent = "Copy";
          }, 1200);
        }
        toast(ok ? i18n.t("chat.copied") : i18n.t("chat.copy_failed"), ok ? "success" : "error");
      }
    )
  );

  if (msg.role === "user" && msg.id && state.activeConvId) {
    actions.append(
      makeActionBtn(
        "Edit",
        "Edit and resend from here",
        ["M12 20h9", "M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"],
        () => openInlineMessageEdit(wrap, msg)
      )
    );
  }

  if (msg.role === "assistant" && msg.id && state.activeConvId) {
    const prevUser = index > 0 ? [...allMessages.slice(0, index)].reverse().find((m) => m.role === "user") : null;
    const versions = prevUser ? state.regenVersions.get(prevUser.id) : null;
    if (versions && versions.length > 1) {
      let curIdx = versions.findIndex((v) => v.id === msg.id);
      if (curIdx < 0) curIdx = versions.length - 1;
      const switcher = el("span", { class: "msg-version-switcher" }, [
        el("button", {
          type: "button",
          class: "msg-action-btn",
          text: "‹",
          onclick: () => {
            const next = versions[(curIdx - 1 + versions.length) % versions.length];
            renderMarkdownInto(bubble, next.content || "");
            updateMessageMeta(meta, next.statistics || next, "");
            curIdx = (curIdx - 1 + versions.length) % versions.length;
            const versionLabel = switcher.querySelector(".ver-label");
            if (versionLabel) versionLabel.textContent = `${curIdx + 1} / ${versions.length}`;
          },
        }),
        el("span", { class: "ver-label", text: `${curIdx + 1} / ${versions.length}` }),
        el("button", {
          type: "button",
          class: "msg-action-btn",
          text: "›",
          onclick: () => {
            const next = versions[(curIdx + 1) % versions.length];
            renderMarkdownInto(bubble, next.content || "");
            updateMessageMeta(meta, next.statistics || next, "");
            curIdx = (curIdx + 1) % versions.length;
            const versionLabel = switcher.querySelector(".ver-label");
            if (versionLabel) versionLabel.textContent = `${curIdx + 1} / ${versions.length}`;
          },
        }),
      ]);
      actions.append(switcher);
    }
    actions.append(
      makeActionBtn(
        "Regenerate",
        "Regenerate response",
        ["M21 12a9 9 0 1 1-2.64-6.36", "M21 3v6h-6"],
        () => regenerateAssistantMessage(msg, prevUser)
      )
    );
  }

  if (msg.id && state.activeConvId) {
    const conversationId = state.activeConvId;
    actions.append(
      makeActionBtn(
        "Branch",
        "Fork conversation from this message",
        ["M6 3v12", "M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", "M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6z", "M18 9a9 9 0 0 1-9 9"],
        async () => {
          try {
            const forked = await api.branchConversation(conversationId, { up_to_message_id: msg.id });
            state.conversations.unshift(forked);
            await selectConversation(forked.id);
            toast("Branched conversation", "success");
          } catch (err) {
            toast(err.message, "error");
          }
        }
      ),
      makeActionBtn(
        "Export",
        "Export message as Markdown",
        ["M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4", "M7 10l5 5 5-5", "M12 15V3"],
        () => {
          const blob = new Blob([msg.content || ""], { type: "text/markdown" });
          const a = el("a", { href: URL.createObjectURL(blob), download: `message-${msg.id.slice(0, 8)}.md` });
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 1000);
          toast(i18n.t("chat.message_exported"), "success");
        }
      ),
      makeActionBtn(
        "Delete",
        "Delete message",
        ["M3 6h18", "M8 6V4h8v2", "M19 6l-1 14H6L5 6"],
        async () => {
          try {
            if (state.activeConvId !== conversationId) return;
            await api.deleteMessage(conversationId, msg.id, false);
            if (state.activeConvId === conversationId) await selectConversation(conversationId);
            toast(i18n.t("chat.message_deleted"));
          } catch (err) {
            toast(err.message, "error");
          }
        },
        "msg-action-btn-danger"
      )
    );
  }
  footer.append(el("div", { class: "message-meta-actions-row" }, [meta, actions]));

  const finishReason = msg.statistics?.finish_reason || msg.finish_reason;
  if (msg.role === "assistant" && finishReason === "length") {
    footer.append(
      el("button", {
        type: "button",
        class: "btn btn-xs btn-primary btn-continue-gen",
        text: i18n.t("chat.continue_segment"),
        onclick: () => continueCutOffGeneration(),
      })
    );
  }

  wrap.append(footer);
  return wrap;
}

function openInlineMessageEdit(wrapEl, msg) {
  const conversationId = state.activeConvId;
  const bubble = wrapEl.querySelector(".message-bubble");
  if (!bubble || wrapEl.querySelector(".msg-edit-box")) return;
  const orig = msg.content || "";
  bubble.hidden = true;
  const ta = el("textarea", { class: "textarea", rows: "3" });
  ta.value = orig;
  const box = el("div", { class: "msg-edit-box" }, [
    ta,
    el("div", { class: "msg-edit-actions" }, [
      el("button", {
        type: "button",
        class: "btn btn-xs btn-ghost",
        text: "Cancel",
        onclick: () => {
          box.remove();
          bubble.hidden = false;
        },
      }),
      el("button", {
        type: "button",
        class: "btn btn-xs btn-primary",
        text: "Save & Resend",
        onclick: async () => {
          const nextText = ta.value.trim();
          if (!nextText) return;
          try {
            if (!conversationId || state.activeConvId !== conversationId) return;
            await api.deleteMessage(conversationId, msg.id, true);
            if (state.activeConvId !== conversationId) return;
            await selectConversation(conversationId);
            $("chat-input").value = nextText;
            $("chat-form").requestSubmit();
          } catch (err) {
            toast(err.message, "error");
          }
        },
      }),
    ]),
  ]);
  wrapEl.insertBefore(box, bubble);
  ta.focus();
}

async function regenerateAssistantMessage(assistantMsg, prevUserMsg) {
  clearPausedGeneration();
  if (!state.activeConvId || !prevUserMsg) {
    toast("No preceding user prompt found to regenerate", "error");
    return;
  }
  const list = state.regenVersions.get(prevUserMsg.id) || [];
  if (!list.some((item) => item.id === assistantMsg.id)) {
    list.push({ ...assistantMsg });
    state.regenVersions.set(prevUserMsg.id, list);
  }
  try {
    await api.deleteMessage(state.activeConvId, prevUserMsg.id, true);
    await selectConversation(state.activeConvId);
    $("chat-input").value = prevUserMsg.content;
    $("chat-form").requestSubmit();
  } catch (err) {
    toast(err.message, "error");
  }
}

function continueCutOffGeneration() {
  $("chat-input").value = i18n.t("chat.continuation_instruction");
  $("chat-form").requestSubmit();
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
  if ((stats?.state === "running" || stats?.state === "queued") && stats?.ttft_seconds == null) {
    frag.append(makeMetricPill("latency", "Prompt eval…"));
  }
  if (stats?.tokens_per_second) {
    frag.append(makeMetricPill("speed", `${Number(stats.tokens_per_second).toFixed(1)} tok/s`));
  }
  if (stats?.ttft_seconds != null) {
    frag.append(makeMetricPill("latency", `TTFT ${Number(stats.ttft_seconds).toFixed(2)}s`));
  }
  if (stats?.output_tokens != null) {
    const prefix = stats.output_tokens_source === "estimate" ? "~" : "";
    const pill = makeMetricPill("tokens", prefix + stats.output_tokens + " tok");
    if (prefix) pill.title = i18n.t("chat.token_estimate");
    frag.append(pill);
  }
  if (stats?.execution_device) {
    frag.append(makeMetricPill("device", stats.execution_device));
  }
  if (stats?.error_code) {
    const errText = stats.error_detail ? `${stats.error_code}: ${stats.error_detail}` : stats.error_code;
    frag.append(makeMetricPill("error", errText, "metric-pill-error"));
  }
  metaNode.append(frag);
}

function renderEngineDiagnostics(status) {
  state.engineStatus = status;
  const grid = $("diag-meta-grid");
  const errBox = $("diag-error-box");
  const stderrEl = $("diag-stderr-tail");
  if (!grid) return;

  const engineName = status?.engine || "llama-server";
  const hasErr = Boolean(status?.last_error_code || status?.last_error_detail);
  const running = Boolean(status?.running);

  const modelBase = status?.model_path ? status.model_path.split("/").pop() : "—";
  const kvTag =
    status?.cache_type_k || status?.cache_type_v
      ? `${status.cache_type_k || "—"} / ${status.cache_type_v || "—"}`
      : "—";
  const items = [
    ["Engine", engineName],
    ["State / PID", running ? `Running · PID ${status.pid || "?"}` : status?.available ? "External" : "Stopped"],
    ["Model", modelBase],
    ["Context (n_ctx)", status?.context_size != null ? String(status.context_size) : "—"],
    ["GPU Layers", status?.gpu_layers != null ? String(status.gpu_layers) : "—"],
    ["KV Cache (K/V)", kvTag],
    ["CPU MoE", status?.n_cpu_moe != null ? `Partial (--n-cpu-moe ${status.n_cpu_moe})` : status?.cpu_moe == null ? "—" : status.cpu_moe ? "ON (--cpu-moe)" : "OFF"],
    ["Speculative", status?.spec_type || "Off"],
    ["Vision (mmproj)", status?.vision_enabled && status?.mmproj_path ? status.mmproj_path.split("/").pop() : status?.vision_enabled ? "ON" : "Off"],
    ["Flash Attention", status?.flash_attention == null ? "—" : status.flash_attention ? "ON (-fa on)" : "OFF (-fa off)"],
    ["Endpoint", status?.endpoint_url || "—"],
  ];
  grid.textContent = "";
  for (const [label, value] of items) {
    grid.append(
      el("div", { class: "diag-kv" }, [
        el("span", { class: "diag-kv-label", text: label }),
        el("span", { class: "diag-kv-val", text: value, title: value }),
      ])
    );
  }

  if (errBox) {
    if (hasErr) {
      errBox.hidden = false;
      errBox.textContent = [status.last_error_code, status.last_error_detail].filter(Boolean).join(": ");
    } else {
      errBox.hidden = true;
      errBox.textContent = "";
    }
  }

  if (stderrEl) {
    const lines = Array.isArray(status?.stderr_tail) ? status.stderr_tail : [];
    stderrEl.textContent = lines.length ? lines.join("\n") : "(no stderr output)";
  }
}

async function refreshEngineDiagnostics() {
  try {
    const st = await api.llamaServerStatus();
    renderEngineDiagnostics(st);
  } catch {
    // Non-fatal background refresh
  }
}

/* ---------- Chat Drawer (Model, Custom Instructions, Runtime & KV-Cache) ---------- */

function closeChatDrawers() {
  $("chat-model-drawer").hidden = true;
  $("btn-model-drawer").setAttribute("aria-expanded", "false");
}

function toggleModelDrawer() {
  const willOpen = $("chat-model-drawer").hidden;
  closeChatDrawers();
  if (willOpen) {
    renderDrawerModelList();
    syncRuntimeControlsFromActive();
    syncInstructionsUI();
    $("chat-model-drawer").hidden = false;
    $("btn-model-drawer").setAttribute("aria-expanded", "true");
    $("drawer-model-search").focus();
  }
}

function isVisionCapableModel(model) {
  if (!model) return false;
  const caps = Array.isArray(model.capabilities) ? model.capabilities : [];
  if (caps.includes("vision-input")) return true;
  return Boolean(model.metadata?.mmproj_path);
}

function hasCompanionMmproj(model) {
  return Boolean(model?.metadata?.mmproj_path);
}

function defaultEnableMmprojForModel(model) {
  if (!hasCompanionMmproj(model)) return false;
  const vramBytes = gpuTotalVramBytes();
  const sizeBytes = Number(model?.size_bytes) || 0;
  // Large MoE models on <= 8.5 GiB GPUs default to Fast (mmproj Off) to maximize GPU MoE layers.
  if (isLikelyMoeModel(model) && sizeBytes > 6 * 1024 ** 3 && vramBytes <= 8.5 * 1024 ** 3) {
    return false;
  }
  return true;
}

function updateVisionToggleUI(activeModel) {
  const hasMmproj = hasCompanionMmproj(activeModel);
  const enabled = hasMmproj ? Boolean(state.chatRuntime.enable_mmproj) : false;

  const row = $("rt-vision-row");
  const cb = $("rt-enable-mmproj");
  const stateBadge = $("rt-vision-state");
  if (row) row.hidden = !hasMmproj;
  if (cb && cb.checked !== enabled) cb.checked = enabled;
  if (stateBadge) {
    stateBadge.textContent = enabled
      ? i18n.t("chat.vision_mode_on")
      : i18n.t("chat.vision_mode_fast");
  }

  const topBtn = $("btn-topbar-vision");
  const topLabel = $("topbar-vision-label");
  if (topBtn) {
    topBtn.hidden = !hasMmproj;
    topBtn.setAttribute("aria-pressed", String(enabled));
    if (hasMmproj) {
      const mmName = activeModel?.metadata?.mmproj_path
        ? activeModel.metadata.mmproj_path.split("/").pop()
        : "mmproj";
      topBtn.title = `${i18n.t("chat.vision_toggle_label")} (${mmName}) — ${
        enabled ? i18n.t("chat.vision_mode_on") : i18n.t("chat.vision_mode_fast")
      }`;
    }
  }
  if (topLabel) {
    topLabel.textContent = enabled
      ? i18n.t("chat.vision_topbar_on")
      : i18n.t("chat.vision_topbar_fast");
  }
}

function updateStrataPillUI(st) {
  const btn = $("btn-topbar-strata");
  const label = $("topbar-strata-label");
  if (!btn) return;
  const visible = Boolean(st && ((st.installed && st.configured) || st.running || st.available));
  btn.hidden = !visible;
  const active = Boolean(st && (st.running || st.available));
  btn.setAttribute("aria-pressed", String(active));
  if (label) {
    label.textContent = active
      ? i18n.t("chat.strata_topbar_on")
      : i18n.t("chat.strata_topbar_off");
  }
  if (visible) {
    const modelLabel = st.model_name ? ` · ${st.model_name}` : "";
    btn.title = `${i18n.t("chat.strata_tooltip")}${modelLabel}`;
  }
}

async function refreshStrataStatus() {
  try {
    const st = await api.strataStatus();
    state.strataStatus = st;
    updateStrataPillUI(st);
    const liveCtx = Number(st?.context_length ?? st?.context_size);
    const maxCtx = Number(st?.max_context_length ?? 81920);
    if (Number.isFinite(liveCtx) && liveCtx >= CTX_MIN_TOKENS) {
      let syncedActive = false;
      const selectedId = $("chat-model-select")?.value || "";
      for (const m of state.textModels) {
        if (
          m.backend === "strata" &&
          (m.id === st.model_id ||
            (st.model_name && m.location === st.model_name) ||
            (st.profile_path && m.metadata?.strata_profile === st.profile_path))
        ) {
          m.metadata = {
            ...(m.metadata || {}),
            context_length: liveCtx,
            max_context_length: Math.max(maxCtx, liveCtx),
            ...(st.profile_path ? { strata_profile: st.profile_path } : {}),
          };
          m.parameters = { ...(m.parameters || {}), context_size: liveCtx };
          if (m.id === selectedId) syncedActive = true;
        }
      }
      if (syncedActive) {
        state.chatRuntime.context_size = liveCtx;
        saveRuntimeForModel(selectedId, state.chatRuntime);
        const drawerClosed = $("chat-model-drawer")?.hidden !== false;
        if (drawerClosed) {
          updateRuntimeVramEstimate(false, { ctxOverride: liveCtx });
        } else {
          updateContextRing();
        }
      }
    }
    return st;
  } catch {
    updateStrataPillUI(null);
    return null;
  }
}

function resolveSpecModeFromParams(params) {
  if (!params || typeof params !== "object") return "auto";
  const valid = ["auto", "ngram-mod", "draft-dflash2", "draft-mtp", "draft-simple-0.8b", "none"];
  if (params.spec_mode && valid.includes(params.spec_mode)) {
    return params.spec_mode;
  }
  if (params.spec_type === "none") return "none";
  if (params.spec_type === "ngram-mod" || params.spec_type === "ngram-simple") return "ngram-mod";
  if (
    params.spec_type === "draft-simple" ||
    (params.draft_model_path && /0\.[4-9]b/i.test(params.draft_model_path))
  ) {
    return "draft-simple-0.8b";
  }
  if (params.spec_type === "draft-dflash2" || params.spec_type === "draft-dflash") {
    return "draft-dflash2";
  }
  if (params.spec_type === "draft-mtp") return "draft-mtp";
  return "auto";
}

function resolveSpecRequestFields(specMode, activeModel) {
  const mode = specMode || "auto";
  if (mode === "none") {
    return { spec_type: "none", draft_model_path: null };
  }
  if (mode === "ngram-mod") {
    return { spec_type: "ngram-mod", draft_model_path: null };
  }
  if (mode === "draft-dflash2") {
    return {
      spec_type: "draft-dflash2",
      draft_model_path: activeModel?.metadata?.companion_draft_path || null,
    };
  }
  if (mode === "draft-mtp") {
    return { spec_type: "draft-mtp", draft_model_path: null };
  }
  if (mode === "draft-simple-0.8b") {
    let smallPath = activeModel?.metadata?.companion_small_draft_path || null;
    if (!smallPath) {
      const smallModel = state.textModels.find(
        (m) =>
          m.id !== activeModel?.id &&
          m.backend === "llama.cpp" &&
          m.location &&
          /(?:^|[-_.])(0\.[4-9]|1\.[0-5])b(?:$|[-_.])/i.test(m.location)
      );
      smallPath = smallModel?.location || null;
    }
    return { spec_type: "draft-simple", draft_model_path: smallPath };
  }
  return { spec_type: "auto", draft_model_path: null };
}

function updateModelPill() {
  const modelId = $("chat-model-select").value;
  const m = state.textModels.find((item) => item.id === modelId);
  const pillBtn = $("btn-model-drawer");
  const nameEl = $("model-pill-name");
  const quantEl = $("model-pill-quant");
  const metaEl = $("model-pill-meta");
  updateVisionToggleUI(m);
  if (!m) {
    nameEl.textContent = i18n.t("chat.select_model_pill");
    quantEl.hidden = true;
    if (metaEl) metaEl.textContent = "";
    if (pillBtn) pillBtn.title = i18n.t("chat.select_model_pill");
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
  const kvRamTag = state.chatRuntime.kv_offload === false ? " · KV RAM" : "";
  const visionTag =
    hasCompanionMmproj(m) && state.chatRuntime.enable_mmproj ? " · Vision" : "";
  const strataTag = m.backend === "strata" ? " · Strata" : "";
  const detailedMeta = `${sizeGb}${kvTag}${kvRamTag}${visionTag}${strataTag}`;
  if (metaEl) metaEl.textContent = detailedMeta;
  if (pillBtn) {
    pillBtn.title = `${m.name}${quant ? ` [${quant}]` : ""} · ${detailedMeta}`;
  }
}

/** @param {boolean} [persist] @param {{ctxOverride?: number, fromSlider?: boolean, preserveInput?: boolean}} [opts] */
function updateRuntimeVramEstimate(persist = true, opts = {}) {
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

  const minCtx = CTX_MIN_TOKENS;
  const maxCtx = getModelMaxContext(activeModel);
  const sliderMax = getContextSliderMax(activeModel);
  const ctxSlider = $("rt-ctx");
  const ctxInput = $("rt-ctx-val");
  ctxSlider.min = "0";
  ctxSlider.max = String(CTX_SLIDER_STEPS);
  ctxInput.min = String(minCtx);
  ctxInput.max = String(sliderMax);

  let ctx;
  if (opts.ctxOverride != null && Number.isFinite(Number(opts.ctxOverride))) {
    ctx = Math.max(minCtx, Math.min(sliderMax, Math.round(Number(opts.ctxOverride))));
  } else if (opts.fromSlider) {
    ctx = sliderPosToCtx(ctxSlider.value, minCtx, sliderMax);
  } else {
    const parsedInput = Number(ctxInput.value);
    ctx =
      Number.isFinite(parsedInput) && parsedInput > 0
        ? Math.max(minCtx, Math.min(sliderMax, Math.round(parsedInput)))
        : defaultSafeContextForModel(activeModel);
  }

  const sliderPos = ctxToSliderPos(ctx, minCtx, sliderMax);
  if (!opts.fromSlider && Number(ctxSlider.value) !== sliderPos) {
    ctxSlider.value = String(sliderPos);
  }
  if (!opts.preserveInput && ctxInput.value !== String(ctx)) {
    ctxInput.value = String(ctx);
  }

  const kvK = $("rt-kv-k").value || "f16";
  const kvV = $("rt-kv-v").value || "f16";
  const kvRamOffload = $("rt-kv-ram-offload") ? Boolean($("rt-kv-ram-offload").checked) : false;
  const kvOffload = kvRamOffload ? false : null;
  const ropeScaling = $("rt-rope-scaling")?.value || "auto";
  const flashAttention = $("rt-flash-attn") ? Boolean($("rt-flash-attn").checked) : true;
  const enableMmproj = hasCompanionMmproj(activeModel)
    ? Boolean($("rt-enable-mmproj") ? $("rt-enable-mmproj").checked : defaultEnableMmprojForModel(activeModel))
    : null;
  const specMode = $("rt-spec-type")?.value || "auto";
  const temp = Math.max(0, Math.min(2, Number($("rt-temp").value)));
  const topPEl = $("rt-top-p");
  const minPEl = $("rt-min-p");
  const topP = topPEl
    ? Math.max(0.05, Math.min(1, Number(topPEl.value) || 0.9))
    : (state.chatRuntime.top_p ?? 0.9);
  const minP = minPEl
    ? Math.max(0, Math.min(1, Number(minPEl.value ?? 0.05)))
    : (state.chatRuntime.min_p ?? 0.05);
  const repeatPenalty = Math.max(1.0, Math.min(1.3, Number($("rt-repeat-penalty")?.value) || 1.05));
  const rawThreads = Number($("rt-threads")?.value || 0);
  const threads = Number.isFinite(rawThreads) && rawThreads >= 1 ? Math.min(32, Math.round(rawThreads)) : null;

  state.chatRuntime = {
    gpu_offload_mode: mode,
    gpu_layers: rawLayers,
    context_size: ctx,
    cache_type_k: kvK,
    cache_type_v: kvV,
    kv_offload: kvOffload,
    rope_scaling: ropeScaling,
    flash_attention: flashAttention,
    enable_mmproj: enableMmproj,
    spec_mode: specMode,
    temperature: temp,
    top_p: topP,
    min_p: minP,
    repeat_penalty: repeatPenalty,
    threads,
    max_tokens: null,
  };

  // Update numeric badges & active preset pills
  const runnerManaged = activeModel?.backend === "ollama";
  $("rt-gpu-mode").disabled = runnerManaged;
  layersSlider.disabled = runnerManaged;
  $("rt-gpu-layers-val").textContent = runnerManaged
    ? "Ollama"
    : rawLayers === 0
      ? i18n.t("chat.runtime_gpu_cpu")
      : rawLayers >= maxLayers
        ? i18n.t("chat.runtime_gpu_all", { max: maxLayers })
        : `${rawLayers} / ${maxLayers}`;

  for (const btn of document.querySelectorAll("#rt-ctx-presets [data-ctx-preset]")) {
    if (btn.dataset.ctxPreset === "max") {
      btn.classList.toggle("active", ctx === maxCtx);
      btn.title = `${maxCtx}`;
    } else {
      const presetVal = Number(btn.dataset.ctxPreset);
      btn.hidden = presetVal > sliderMax;
      btn.classList.toggle("active", presetVal === ctx && ctx !== maxCtx);
    }
  }

  $("rt-temp-val").textContent = temp.toFixed(2);
  for (const btn of document.querySelectorAll("#rt-temp-presets [data-temp-preset]")) {
    btn.classList.toggle("active", Math.abs(Number(btn.dataset.tempPreset) - temp) < 0.001);
  }

  if ($("rt-repeat-penalty-val")) {
    $("rt-repeat-penalty-val").textContent = repeatPenalty.toFixed(2);
  }
  if ($("rt-threads-val")) {
    $("rt-threads-val").textContent = threads ? String(threads) : i18n.t("chat.runtime_threads_auto");
  }

  // Live VRAM estimation badge
  const badge = $("rt-vram-estimate");
  if (badge) {
    const est = estimateLlmVram(activeModel, state.chatRuntime);
    const detectedVram = detectedGpuVramBytes();
    badge.title = i18n.t("chat.runtime_vram_breakdown", {
      weights: formatBytes(est.weightsOnGpu),
      kv: formatBytes(est.kvCacheBytes),
    });

    if (activeModel?.backend === "ollama") {
      badge.className = "badge vram-est-badge";
      badge.title = badge.textContent = i18n.t("chat.ollama_device");
    } else if (mode === "cpu" || est.offloadLayers === 0) {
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
  updateContextRing();
}

function syncRuntimeControlsFromActive() {
  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  const modelId = $("chat-model-select").value;
  const activeModel = state.textModels.find((m) => m.id === modelId) || null;
  const maxLayers = getModelMaxLayers(activeModel);
  const savedStore = loadRuntimeStore();
  const savedForModel = (modelId && savedStore.models[modelId]) || {};
  const convMatchesModel = activeConv && activeConv.model_id === modelId;
  const convParams = convMatchesModel ? activeConv.parameters || {} : {};
  const modelParams = activeModel?.parameters || {};
  const merged = {
    ...state.chatRuntime,
    ...(savedStore.global || {}),
    ...modelParams,
    ...convParams,
    ...savedForModel,
  };
  const maxCtx = getModelMaxContext(activeModel);
  const sliderMax = getContextSliderMax(activeModel);
  const mode = merged.gpu_offload_mode || (merged.device === "cpu" ? "cpu" : "auto");
  const rawLayers = merged.gpu_layers ?? (mode === "cpu" ? 0 : maxLayers);
  const layers = mode === "cpu" ? 0 : Math.min(maxLayers, Math.max(0, Number(rawLayers) || 0));

  // For Strata models, prefer the live profile/server --max-context over stale localStorage.
  const strataLiveCtx = getStrataActiveContext(activeModel);
  const explicitCtx =
    activeModel?.backend === "strata"
      ? strataLiveCtx
      : (savedForModel.context_size ?? modelParams.context_size ?? convParams.context_size ?? null);
  const ctx =
    explicitCtx != null && Number.isFinite(Number(explicitCtx)) && Number(explicitCtx) >= CTX_MIN_TOKENS
      ? Math.max(CTX_MIN_TOKENS, Math.min(sliderMax, Math.round(Number(explicitCtx))))
      : defaultSafeContextForModel(activeModel);

  const largeMoe =
    activeModel &&
    isLikelyMoeModel(activeModel) &&
    (Number(activeModel.size_bytes) || 0) > gpuTotalVramBytes() * 0.9;
  const defaultKv = largeMoe ? "q8_0" : "f16";
  const kvK =
    savedForModel.cache_type_k || modelParams.cache_type_k || convParams.cache_type_k || defaultKv;
  const kvV =
    savedForModel.cache_type_v || modelParams.cache_type_v || convParams.cache_type_v || defaultKv;
  const enableMmproj =
    typeof savedForModel.enable_mmproj === "boolean"
      ? savedForModel.enable_mmproj
      : typeof modelParams.enable_mmproj === "boolean"
        ? modelParams.enable_mmproj
        : defaultEnableMmprojForModel(activeModel);
  const specMode = resolveSpecModeFromParams(merged);
  const temp = merged.temperature ?? state.localPrefs.llmTemp ?? 0.7;
  const repeatPenalty = Math.max(1.0, Math.min(1.3, Number(merged.repeat_penalty ?? 1.05)));
  const threads =
    merged.threads != null && Number.isFinite(Number(merged.threads)) && Number(merged.threads) >= 1
      ? Math.min(32, Math.round(Number(merged.threads)))
      : 0;

  $("rt-gpu-mode").value = mode;
  $("rt-gpu-layers").max = String(maxLayers);
  $("rt-gpu-layers").value = String(layers);
  $("rt-ctx").min = "0";
  $("rt-ctx").max = String(CTX_SLIDER_STEPS);
  $("rt-ctx").value = String(ctxToSliderPos(ctx, CTX_MIN_TOKENS, sliderMax));
  $("rt-ctx-val").min = String(CTX_MIN_TOKENS);
  $("rt-ctx-val").max = String(sliderMax);
  $("rt-ctx-val").value = String(ctx);
  $("rt-kv-k").value = kvK;
  $("rt-kv-v").value = kvV;
  if ($("rt-kv-ram-offload")) $("rt-kv-ram-offload").checked = merged.kv_offload === false;
  if ($("rt-rope-scaling")) $("rt-rope-scaling").value = merged.rope_scaling || "auto";
  if ($("rt-flash-attn")) $("rt-flash-attn").checked = merged.flash_attention !== false;
  if ($("rt-enable-mmproj")) $("rt-enable-mmproj").checked = Boolean(enableMmproj);
  if ($("rt-spec-type")) $("rt-spec-type").value = specMode;
  $("rt-temp").value = String(temp);
  state.chatRuntime.top_p = merged.top_p ?? 0.9;
  state.chatRuntime.min_p = merged.min_p ?? 0.05;
  if ($("rt-top-p")) $("rt-top-p").value = String(state.chatRuntime.top_p);
  if ($("rt-min-p")) $("rt-min-p").value = String(state.chatRuntime.min_p);
  if ($("rt-repeat-penalty")) $("rt-repeat-penalty").value = repeatPenalty.toFixed(2);
  if ($("rt-threads")) $("rt-threads").value = String(threads);
  updateRuntimeVramEstimate(false, { ctxOverride: ctx });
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
          isVisionCapableModel(m) ? el("span", { class: "badge badge-quant", text: "Vision" }) : null,
          el("span", { class: "mono-tag", text: gb }),
          fit ? el("span", { class: fit.cls, text: fit.label }) : null,
        ]),
      ]
    );
    list.append(item);
  }
}

function offloadSettings(model, mode, layers) {
  // Ollama schedules its own device. Do not send llama.cpp GPU overrides.
  if (model?.backend === "ollama") return { device: "cpu", gpu_offload_mode: "cpu", gpu_layers: 0 };
  return { device: mode === "cpu" ? "cpu" : "auto", gpu_offload_mode: mode, gpu_layers: layers };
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

function updateInstructionsTokenBadge() {
  const badge = $("instructions-token-badge");
  if (!badge) return;
  const text = $("chat-system-prompt")?.value || "";
  badge.textContent = `~${estimateTokensApprox(text)} tok`;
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
  updateInstructionsTokenBadge();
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
      const nextParams = { system_prompt: text };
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

/** @param {{onSelect?:(path: string)=>void, initialPath?:string}|Event} [options] */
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

function splitInlineThinkTags(content, existingReasoning = "") {
  const text = String(content || "");
  const reasoning = String(existingReasoning || "");
  if (reasoning || !text.includes("<think>")) {
    return { content: text, reasoning };
  }
  const openIdx = text.indexOf("<think>");
  const closeIdx = text.indexOf("</think>", openIdx + 7);
  if (closeIdx >= 0) {
    const extracted = text.slice(openIdx + 7, closeIdx).trim();
    const rest = (text.slice(0, openIdx) + text.slice(closeIdx + 8)).replace(/^\s+/, "");
    return { content: rest, reasoning: extracted };
  }
  // Unclosed <think> while actively streaming
  return {
    content: text.slice(0, openIdx).trim(),
    reasoning: text.slice(openIdx + 7).trimStart(),
  };
}

function flushStreamFrame(forceMeta = false) {
  if (state.streamRaf) {
    cancelAnimationFrame(state.streamRaf);
    state.streamRaf = 0;
  }
  const pending = state.streamPending;
  const node = state.streamNode;
  if (!pending || !node) return;
  state.streamPending = null;
  state.streamLastSnapshot = pending;

  const box = $("chat-messages");
  const isTerminal = ["completed", "failed", "cancelled", "interrupted"].includes(pending.state);
  const isActive = pending.state === "running" || pending.state === "queued";
  const parsed = splitInlineThinkTags(pending.content, pending.reasoning_content);
  const combinedContent = parsed.content;
  const combinedReasoning = parsed.reasoning;
  const hasContent = Boolean(combinedContent.trim());
  const hasReasoning = Boolean(combinedReasoning.trim());

  if (state.streamMsgObj) {
    state.streamMsgObj.content = combinedContent;
    state.streamMsgObj.reasoning_content = combinedReasoning;
  }

  const bubble = node.querySelector(".message-bubble");
  if (bubble) {
    if (hasContent) {
      renderMarkdownInto(bubble, combinedContent);
    } else if (isActive) {
      bubble.textContent = hasReasoning ? "" : "…";
    } else {
      bubble.textContent = "";
    }
  }

  const rBlock = node.querySelector(".reasoning-block");
  if (rBlock instanceof HTMLDetailsElement) {
    if (hasReasoning) {
      rBlock.hidden = false;
      const reasoning = rBlock.querySelector(".reasoning-content");
      if (reasoning) reasoning.textContent = combinedReasoning;
      if (!hasContent && !isTerminal) {
        rBlock.open = true;
        rBlock.classList.add("reasoning-streaming");
      } else {
        rBlock.classList.remove("reasoning-streaming");
        if (!node.dataset.reasoningAutoCollapsed) {
          rBlock.open = false;
          node.dataset.reasoningAutoCollapsed = "1";
        }
      }
    } else if (isTerminal) {
      rBlock.classList.remove("reasoning-streaming");
    }
  }

  // Inline error detail box on failed message bubbles
  let errNode = node.querySelector(".message-error-detail");
  if (pending.state === "failed" && (pending.error_detail || pending.error_code)) {
    const errText = [pending.error_code, pending.error_detail].filter(Boolean).join(": ");
    if (errNode) errNode.remove();
    errNode = renderErrorDetailBox(errText);
    const footer = node.querySelector(".message-footer") || node.querySelector(".message-meta");
    node.insertBefore(errNode, footer);
  } else if (errNode) {
    errNode.remove();
  }

  const now = performance.now();
  if (forceMeta || isTerminal || now - state.streamLastMetaAt >= 150) {
    const mergedOutTok = pending.output_tokens ?? estimateTokensApprox(combinedContent + combinedReasoning);
    const meta = node.querySelector(".message-meta");
    if (meta) updateMessageMeta(meta, pending, "");
    updateContextRing({
      promptTokens: pending.input_tokens ?? null,
      generatedTokens: mergedOutTok,
      estimated: pending.output_tokens_source === "estimate" || pending.output_tokens == null || pending.input_tokens == null,
      totalInputTokens: pending.input_tokens ?? 0,
      totalOutputTokens: mergedOutTok,
      peakContextTokens: 0,
    });
    state.streamLastMetaAt = now;
  }

  if (isTerminal && pending.finish_reason === "length") {
    const footer = node.querySelector(".message-footer");
    if (footer && !footer.querySelector(".btn-continue-gen")) {
      footer.append(
        el("button", {
          type: "button",
          class: "btn btn-xs btn-primary btn-continue-gen",
          text: i18n.t("chat.continue_segment"),
          onclick: () => continueCutOffGeneration(),
        })
      );
    }
  }

  if (state.autoScrollPinned) {
    box.scrollTop = box.scrollHeight;
  }
}

function scheduleStreamUpdate(record) {
  if (!record || !state.streamNode || record.id !== state.activeTextJobId) return;
  if (
    state.streamLastSnapshot &&
    record.sequence != null &&
    state.streamLastSnapshot.sequence != null &&
    record.sequence < state.streamLastSnapshot.sequence
  ) {
    return;
  }
  const prev = state.streamLastSnapshot;
  if (state.streamPending && state.streamPending.sequence > record.sequence) return;
  state.streamPending = record;
  const firstVisibleDelta =
    !prev ||
    (!prev.content && Boolean(record.content)) ||
    (!prev.reasoning_content && Boolean(record.reasoning_content));
  if (firstVisibleDelta) {
    flushStreamFrame(true);
    return;
  }
  if (!state.streamRaf) {
    state.streamRaf = requestAnimationFrame(() => flushStreamFrame(false));
  }
}

function stopAgentPolling() {
  if (state.activeAgentPollTimer) {
    clearTimeout(state.activeAgentPollTimer);
    state.activeAgentPollTimer = 0;
  }
  if (state.activeAgentTickTimer) {
    clearInterval(state.activeAgentTickTimer);
    state.activeAgentTickTimer = 0;
  }
  state.onActiveAgentSnapshot = null;
  state.activeAgentRunId = null;
  state.activeAgentContext = null;
}

function buildAgentStepRows(runId, steps, allowApprovalButtons) {
  const list = el("div", { class: "agent-step-list" });
  for (const step of steps) {
    const toolName = step.tool || step.id;
    const target = step.path || (step.summary && step.summary !== toolName ? step.summary : "");
    const dur =
      step.state === "running"
        ? " · …"
        : step.duration_ms != null
          ? ` · ${(step.duration_ms / 1000).toFixed(1)}s`
          : "";
    const err = step.error_code ? ` · ${step.error_code}` : "";
    const titleChildren = [el("span", { class: "agent-step-tool", text: toolName })];
    if (target) {
      titleChildren.push(el("span", { class: "agent-step-target", text: `→ ${target}` }));
    }
    const topRow = el("div", { class: "agent-step-row-top" }, [
      el("span", { class: "agent-step-title" }, titleChildren),
      el("span", { class: "mono-tag", text: `${step.state}${dur}${err}` }),
    ]);
    /** @type {HTMLElement[]} */
    const rowChildren = [topRow];

    if (step.result_preview) {
      rowChildren.push(el("div", { class: "agent-step-preview", text: step.result_preview }));
    }

    const proposalId = step.proposal_id || step.proposal?.id;
    const isWaitingApproval = step.state === "waiting" || step.state === "awaiting_approval";
    if (allowApprovalButtons && isWaitingApproval && proposalId) {
      if (step.diff) {
        rowChildren.push(
          el("details", { class: "reasoning-block" }, [
            el("summary", { text: `Podgląd zmian (${target || toolName})` }),
            el("pre", { class: "agent-diff-preview", text: step.diff }),
          ])
        );
      }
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
              ev.currentTarget.disabled = false;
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
              ev.currentTarget.disabled = false;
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

function buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams, agentMsgObj = null) {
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

  const errHint = el("div", { class: "message-error-detail", hidden: "" });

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
    errHint.hidden = true;
    errHint.textContent = "";
    const origLabel = grantBtn.textContent;
    grantBtn.disabled = true;
    grantBtn.textContent = "Udostępnianie…";
    try {
      await api.grantAgentFolder(convId, chosen, writeCheck.checked);
      toast(i18n.t("agents.folder_req_resuming"), "success");
      const resumed = await api.retryAgentRun(runId, sharedParams || null);
      card.remove();
      trackAgentRunInline(convId, resumed.id, assistantEl, sharedParams, agentMsgObj);
    } catch (err) {
      grantBtn.disabled = false;
      grantBtn.textContent = origLabel;
      errHint.textContent = err.message || "Nie udało się przyznać dostępu do katalogu.";
      errHint.hidden = false;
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
    errHint,
    el("div", { class: "agent-folder-request-actions" }, [grantBtn, dismissBtn]),
  ]);
  return card;
}

function trackAgentRunInline(convId, runId, assistantEl, sharedParams = null, agentMsgObj = null) {
  stopAgentPolling();
  state.activeAgentRunId = runId;
  syncComposerActionButtons();

  const box = $("chat-messages");
  const bubble = assistantEl.querySelector(".message-bubble");
  const meta = assistantEl.querySelector(".message-meta");
  const startedAt = performance.now();
  let handlingTerminal = false;
  let thinkingUserOpen = true;
  let lastSnap = null;
  let timerNode = null;
  const notifiedApprovalSteps = new Set();

  const formatElapsed = () => `${((performance.now() - startedAt) / 1000).toFixed(1)}s`;

  const renderProgress = (snap) => {
    lastSnap = snap;
    const steps = snap.steps || [];
    const liveTurn = snap.live_turn || null;
    const awaitingSteps = steps.filter(
      (s) => (s.state === "waiting" || s.state === "awaiting_approval") && (s.proposal_id || s.proposal?.id)
    );
    const hasApproval = awaitingSteps.length > 0;
    for (const st of awaitingSteps) {
      const stepKey = String(st.id || st.proposal_id || st.proposal?.id || "approval");
      if (!notifiedApprovalSteps.has(stepKey)) {
        notifiedApprovalSteps.add(stepKey);
        notifyUser({
          title: "OmniCore Agent — Wymagane zatwierdzenie",
          body: st.summary || st.tool || i18n.t("agents.run_awaiting_approval"),
          kind: "approval",
        });
      }
    }
    const stepNum = Math.max(1, steps.length + (liveTurn ? 1 : 0));
    const headerText =
      snap.state === "queued"
        ? i18n.t("agents.run_queued", { id: runId.slice(0, 8) })
        : hasApproval
          ? i18n.t("agents.run_awaiting_approval")
          : i18n.t("agents.run_running", { steps: stepNum });

    timerNode = el("span", { class: "agent-live-timer", text: formatElapsed() });
    const phaseLabel =
      liveTurn?.phase === "thinking"
        ? "THINKING"
        : liveTurn?.phase === "tool_call"
          ? "TOOL"
          : liveTurn?.phase === "responding"
            ? "STREAMING"
            : snap.state.toUpperCase();

    /** @type {HTMLElement[]} */
    const panelChildren = [
      el("div", { class: "agent-progress-header" }, [
        el("span", { text: headerText }),
        el("span", { class: "agent-progress-badges" }, [
          timerNode,
          el("span", { class: "badge badge-active", text: phaseLabel }),
        ]),
      ]),
    ];

    if (liveTurn?.reasoning_content) {
      const thinkDetails = el("details", { class: "reasoning-block reasoning-streaming" }, [
        el("summary", {
          text: `${i18n.t("chat.thinking_label")} (${i18n.t("chat.turn")} ${liveTurn.turn || 1})${
            liveTurn.output_tokens ? ` · ${liveTurn.output_tokens} tok` : ""
          }${liveTurn.tokens_per_second ? ` · ${liveTurn.tokens_per_second} tok/s` : ""}`,
        }),
        el("div", { class: "reasoning-content", text: liveTurn.reasoning_content }),
      ]);
      thinkDetails.open = thinkingUserOpen;
      thinkDetails.addEventListener("toggle", () => {
        thinkingUserOpen = thinkDetails.open;
      });
      panelChildren.push(thinkDetails);
    }

    if (steps.length) {
      panelChildren.push(buildAgentStepRows(runId, steps, true));
    }

    if (liveTurn?.phase === "tool_call" && liveTurn.tool_name) {
      const targetText = liveTurn.tool_target ? `→ ${liveTurn.tool_target}` : "";
      const liveStats = [
        liveTurn.bytes ? `${formatBytes(liveTurn.bytes)}` : null,
        liveTurn.output_tokens ? `${liveTurn.output_tokens} tok` : null,
        liveTurn.tokens_per_second ? `${liveTurn.tokens_per_second} tok/s` : null,
        liveTurn.elapsed_ms != null ? `${(liveTurn.elapsed_ms / 1000).toFixed(1)}s` : null,
      ]
        .filter(Boolean)
        .join(" · ");
      const titleBits = [el("span", { class: "agent-step-tool", text: liveTurn.tool_name })];
      if (targetText) titleBits.push(el("span", { class: "agent-step-target", text: targetText }));
      panelChildren.push(
        el("div", { class: "agent-step-row agent-step-row-streaming" }, [
          el("div", { class: "agent-step-row-top" }, [
            el("span", { class: "agent-step-title" }, titleBits),
            el("span", { class: "mono-tag", text: liveStats || "streaming…" }),
          ]),
        ])
      );
    } else if (liveTurn?.phase === "responding" && liveTurn.content_preview) {
      const previewEl = el("div", { class: "agent-live-response-preview" });
      renderMarkdownInto(previewEl, liveTurn.content_preview);
      panelChildren.push(previewEl);
    } else if (liveTurn?.phase === "prompt_eval" && !steps.length) {
      panelChildren.push(
        el("div", { class: "agent-step-preview", text: "Analizowanie kontekstu i narzędzi…" })
      );
    }

    bubble.textContent = "";
    bubble.append(el("div", { class: "agent-progress-panel" }, panelChildren));
    const liveUsage = estimateAgentContextTokens(snap);
    state.activeAgentContext = liveUsage;
    updateContextRing(liveUsage);
    if (state.autoScrollPinned) {
      box.scrollTop = box.scrollHeight;
    }
  };

  const finalizeRun = async (snap) => {
    if (handlingTerminal) return;
    handlingTerminal = true;
    stopAgentPolling();
    syncComposerActionButtons();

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
        steps.some((s) => folderPermCodes.includes(s.error_code) && s.error_reason !== "locked_mode")
    );

    let finalMsg = null;
    if (snap.state === "completed") {
      try {
        const msgs = await api.listMessages(convId);
        if (state.activeConvId === convId) {
          state.activeMessages = msgs;
        }
        if (snap.response_message_id) {
          finalMsg = msgs.find((m) => m.id === snap.response_message_id) || null;
        }
        if (!finalMsg) {
          finalMsg = [...msgs].reverse().find((m) => m.role === "assistant") || null;
        }
      } catch {
        // Fallback to empty check below
      }
      const finalContent = finalMsg?.content || i18n.t("agents.run_completed_empty");
      if (agentMsgObj) {
        agentMsgObj.content = finalContent;
        if (finalMsg?.id) agentMsgObj.id = finalMsg.id;
      }
      renderMarkdownInto(bubble, finalContent);
      if (needsFolderCard) {
        bubble.append(
          el("div", { style: "margin-top: 10px" }, [
            buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams, agentMsgObj),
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
      if (needsFolderCard) {
        notifyUser({
          title: "OmniCore Agent — Wymagany dostęp do katalogu",
          body: snap.requested_folder_path || snap.suggested_folder_name || "Udostępnij katalog, aby wznowić zadanie",
          kind: "approval",
        });
      } else {
        notifyUser({
          title: "OmniCore Agent — Zadanie ukończone",
          body: (finalMsg?.content || "").replace(/\s+/g, " ").trim().slice(0, 140),
          kind: "complete",
        });
      }
    } else if (snap.state === "cancelled") {
      const cancelText = i18n.t("agents.run_cancelled");
      if (agentMsgObj) agentMsgObj.content = cancelText;
      bubble.textContent = cancelText;
    } else if (needsFolderCard) {
      bubble.textContent = "";
      bubble.append(buildInlineFolderRequestCard(convId, runId, snap, assistantEl, sharedParams, agentMsgObj));
      if (meta) updateMessageMeta(meta, snap.statistics || {}, "");
      notifyUser({
        title: "OmniCore Agent — Wymagany dostęp do katalogu",
        body: snap.requested_folder_path || snap.suggested_folder_name || "Udostępnij katalog, aby wznowić zadanie",
        kind: "approval",
      });
    } else {
      const code = snap.error_code || snap.state;
      const failText = i18n.t("agents.run_failed", { code });
      const errDetail = [code, snap.error_detail].filter(Boolean).join(": ");
      if (agentMsgObj) agentMsgObj.content = snap.error_detail ? `${failText}\n${snap.error_detail}` : failText;
      bubble.textContent = failText;
      const existingErr = assistantEl.querySelector(".message-error-detail");
      if (existingErr) existingErr.remove();
      const footer = assistantEl.querySelector(".message-footer") || assistantEl.querySelector(".message-meta");
      assistantEl.insertBefore(renderErrorDetailBox(errDetail), footer);
      if (meta) updateMessageMeta(meta, { ...(snap.statistics || {}), error_code: code }, "");
      toast(failText, "error");
      notifyUser({
        title: "OmniCore Agent — Błąd zadania",
        body: code,
        kind: "error",
      });
    }

    const finalUsage = estimateAgentContextTokens(snap, finalMsg?.statistics || snap.statistics || null);
    state.activeAgentContext = null;
    updateContextRing(finalUsage);
    box.scrollTop = box.scrollHeight;
    refreshConversationArtifacts(convId);
    refreshVramStatus();
    if (state.view === "agents") refreshAgentsView();
  };

  const handleSnapshot = (snap) => {
    if (state.activeAgentRunId !== runId || state.activeConvId !== convId || handlingTerminal) return;
    const terminal = ["completed", "failed", "cancelled", "interrupted"].includes(snap.state);
    if (!terminal) {
      renderProgress(snap);
    } else {
      finalizeRun(snap);
    }
  };

  state.onActiveAgentSnapshot = handleSnapshot;

  // Tick elapsed timer smoothly every 250ms so the user never sees a frozen 0.0s readout
  state.activeAgentTickTimer = setInterval(() => {
    if (state.activeAgentRunId !== runId || handlingTerminal) return;
    if (timerNode && timerNode.isConnected) {
      timerNode.textContent = formatElapsed();
    } else if (!lastSnap) {
      renderProgress({ state: "running", steps: [] });
    }
  }, 250);

  const pollOnce = async () => {
    if (state.activeAgentRunId !== runId || state.activeConvId !== convId || handlingTerminal) return;
    try {
      const snap = await api.getAgentRun(runId);
      handleSnapshot(snap);
      if (!handlingTerminal && state.activeAgentRunId === runId) {
        state.activeAgentPollTimer = setTimeout(pollOnce, 500);
      }
    } catch (err) {
      stopAgentPolling();
      syncComposerActionButtons();
      toast(err.message, "error");
    }
  };

  state.activeAgentPollTimer = setTimeout(pollOnce, 200);
}

async function selectConversation(convId) {
  stopAgentPolling();
  clearPausedGeneration();
  state.activeConvId = convId;
  state.chatSystemPromptOverride = null;
  state.lastTurnPromptTokens = 0;
  state.lastTurnGenTokens = 0;
  state.lastTurnProcessedInput = 0;
  state.lastTurnProcessedOutput = 0;
  state.lastTurnPeakContext = 0;
  updateContextRing({
    promptTokens: 0,
    generatedTokens: 0,
    totalInputTokens: 0,
    totalOutputTokens: 0,
    peakContextTokens: 0,
  });
  renderConversationList();
  closeDrawer();
  const box = $("chat-messages");
  box.textContent = "";
  try {
    const [conv, messages] = await Promise.all([
      api.request("/api/v1/text/conversations/" + encodeURIComponent(convId)),
      api.listMessages(convId),
    ]);
    if (state.activeConvId !== convId) return;
    if (conv) {
      const idx = state.conversations.findIndex((c) => c.id === convId);
      if (idx >= 0) state.conversations[idx] = conv;
    }
    if (conv?.model_id) {
      $("chat-model-select").value = conv.model_id;
    }
    state.activeMessages = messages;
    state.autoScrollPinned = true;
    if ($("btn-scroll-bottom")) $("btn-scroll-bottom").hidden = true;
    syncRuntimeControlsFromActive();
    syncInstructionsUI();
    if (!messages.length) {
      state.lastTurnPromptTokens = 0;
      state.lastTurnGenTokens = 0;
      state.lastTurnProcessedInput = 0;
      state.lastTurnProcessedOutput = 0;
      state.lastTurnPeakContext = 0;
      box.append(
        el("div", { class: "empty-state" }, [
          el("h2", { text: conv?.title || i18n.t("sidebar.new_chat") }),
          el("p", { text: i18n.t("chat.empty_conv_desc") }),
        ])
      );
    } else {
      const frag = document.createDocumentFragment();
      messages.forEach((msg, idx) => frag.append(buildMessageElement(msg, idx, messages)));
      box.append(frag);
      box.scrollTop = box.scrollHeight;
      const lastAst = [...messages].reverse().find((m) => m.role === "assistant");
      const occ = extractMessageContextOccupancy(lastAst?.statistics);
      state.lastTurnPromptTokens = occ.promptTokens;
      state.lastTurnGenTokens = occ.generatedTokens;
      state.lastTurnGeneratedEstimate = lastAst?.statistics?.output_tokens_source === "estimate";
      state.lastTurnProcessedInput = occ.totalInputTokens;
      state.lastTurnProcessedOutput = occ.totalOutputTokens;
      state.lastTurnPeakContext = occ.peakContextTokens;
    }
    updateContextRing();
    refreshConversationArtifacts(convId);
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

function syncComposerActionButtons() {
  const sendBtn = $("btn-chat-send");
  const cancelBtn = $("btn-chat-cancel");
  const pauseBtn = $("btn-chat-pause");

  if (state.textGenerationInFlight) {
    if (sendBtn) {
      sendBtn.hidden = true;
      sendBtn.disabled = true;
    }
    if (cancelBtn) cancelBtn.hidden = false;
    if (pauseBtn) {
      pauseBtn.hidden = false;
      pauseBtn.disabled = !state.activeTextJobId || state.pausingGeneration;
      pauseBtn.dataset.mode = "pause";
      pauseBtn.textContent = i18n.t(state.pausingGeneration ? "chat.stopping" : "chat.stop_continue");
      pauseBtn.classList.remove("is-resume");
    }
    return;
  }

  if (state.activeAgentRunId) {
    if (sendBtn) {
      sendBtn.hidden = true;
      sendBtn.disabled = true;
    }
    if (cancelBtn) cancelBtn.hidden = false;
    if (pauseBtn) {
      pauseBtn.hidden = true;
      pauseBtn.classList.remove("is-resume");
    }
    return;
  }

  const isPaused = Boolean(state.pausedGeneration && state.pausedGeneration.convId === state.activeConvId);
  if (sendBtn) {
    sendBtn.hidden = false;
    sendBtn.disabled = false;
  }
  if (cancelBtn) cancelBtn.hidden = true;
  if (pauseBtn) {
    if (isPaused) {
      pauseBtn.hidden = false;
      pauseBtn.dataset.mode = "resume";
      pauseBtn.disabled = false;
      pauseBtn.textContent = i18n.t("chat.continue_segment");
      pauseBtn.classList.add("is-resume");
    } else {
      pauseBtn.hidden = true;
      pauseBtn.dataset.mode = "pause";
      pauseBtn.textContent = i18n.t(state.pausingGeneration ? "chat.stopping" : "chat.stop_continue");
      pauseBtn.classList.remove("is-resume");
    }
  }
}

function clearPausedGeneration() {
  const prev = state.pausedGeneration;
  if (prev?.node) {
    delete prev.node.dataset.paused;
    prev.node.querySelector(".metric-pill-paused")?.remove();
  }
  state.pausedGeneration = null;
  syncComposerActionButtons();
}

async function streamTextGeneration({
  convId,
  modelId,
  content,
  sharedParams,
  assistantEl,
  streamMsgObj,
  images = [],
  continueGenerationId = "",
}) {
  state.streamNode = assistantEl;
  state.streamMsgObj = streamMsgObj;
  state.streamLastSnapshot = null;
  const streamContext = { convId, modelId, sharedParams, stopOnSubmit: false };
  state.activeStreamContext = streamContext;
  state.streamLastMetaAt = 0;
  state.streamStartedAt = performance.now();
  state.textGenerationInFlight = true;
  state.pausingGeneration = false;

  const initMeta = assistantEl.querySelector(".message-meta");
  if (initMeta) updateMessageMeta(initMeta, { state: "running" }, "");

  syncComposerActionButtons();

  const submitController = new AbortController();
  state.activeTextSubmitAbort = submitController;

  try {
    const submitPayload = {
      content,
      model_id: modelId,
      request_key: makeRequestKey(),
      parameters: sharedParams,
      ...(continueGenerationId ? { continue_generation_id: continueGenerationId } : {}),
      ...(Array.isArray(images) && images.length ? { images } : {}),
    };
    const job = await api.submitGeneration(convId, submitPayload, submitController.signal);
    if (state.activeTextSubmitAbort === submitController) state.activeTextSubmitAbort = null;
    if (!state.textGenerationInFlight || submitController.signal.aborted) {
      api.cancelGeneration(job.id).catch(() => {});
      return;
    }
    state.activeTextJobId = job.id;
    if (streamContext.stopOnSubmit) {
      const stopped = await api.cancelGeneration(job.id);
      scheduleStreamUpdate(stopped);
      flushStreamFrame(true);
      toast(i18n.t("chat.cancelled"));
      return;
    }
    syncComposerActionButtons();
    scheduleStreamUpdate(job);

    const controller = new AbortController();
    state.activeTextStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/text/generations/${encodeURIComponent(job.id)}/stream?cancel_on_disconnect=false`,
      (snap) => {
        if (state.activeStreamContext !== streamContext) return;
        scheduleStreamUpdate(snap);
        if (["completed", "failed", "cancelled", "interrupted"].includes(snap.state)) {
          flushStreamFrame(true);
          rememberStoppedSegment(snap);
          if (snap.state === "completed") {
            notifyUser({
              title: "OmniCore — " + i18n.t("chat.ready_notice"),
              body: (snap.content || "").replace(/\s+/g, " ").trim().slice(0, 140),
              kind: "complete",
            });
            if (state.activeConvId === convId) {
              selectConversation(state.activeConvId).catch(() => {});
            } else if (state.activeConvId) {
              refreshConversationArtifacts(state.activeConvId);
            }
          } else if (snap.state === "failed" && snap.error_code) {
            const friendly =
              snap.error_code === "multimodal_unsupported"
                ? snap.error_detail || i18n.t("chat.multimodal_unsupported")
                : `Generation failed: ${snap.error_code}${snap.error_detail ? ` (${snap.error_detail})` : ""}`;
            toast(friendly, "error");
            notifyUser({
              title: "OmniCore — " + i18n.t("chat.failure_notice"),
              body: friendly,
              kind: "error",
            });
          }
        }
      },
      controller.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") toast(err.message, "error");
  } finally {
    if (state.activeStreamContext !== streamContext) return;
    if (state.streamPending && state.streamNode) {
      flushStreamFrame(true);
    }
    state.pausingGeneration = false;
    state.textGenerationInFlight = false;
    state.activeTextJobId = null;
    state.activeTextStreamAbort = null;
    state.activeTextSubmitAbort = null;
    state.streamNode = null;
    state.streamMsgObj = null;
    state.activeStreamContext = null;
    syncComposerActionButtons();
    refreshVramStatus();
    refreshEngineDiagnostics();
  }
}

async function pauseActiveGeneration() {
  const jobId = state.activeTextJobId;
  const controller = state.activeTextStreamAbort;
  if (!jobId || !controller || state.pausingGeneration) return;
  state.pausingGeneration = true;
  syncComposerActionButtons();
  try {
    const final = await api.cancelGeneration(jobId);
    if (state.activeTextJobId !== jobId) return;
    scheduleStreamUpdate(final);
    flushStreamFrame(true);
    rememberStoppedSegment(final);
    controller.abort();
  } catch (err) {
    if (state.activeTextJobId === jobId) {
      state.pausingGeneration = false;
      syncComposerActionButtons();
      toast(err.message, "error");
    }
  }
}

function rememberStoppedSegment(final) {
  const ctx = state.activeStreamContext;
  const node = state.streamNode;
  if (!state.pausingGeneration || !node?.isConnected || ctx?.convId !== state.activeConvId ||
      final.state !== "cancelled" || !final.content?.trim()) return;
  state.pausedGeneration = { ...ctx, jobId: final.id, node };
  node.dataset.paused = "true";
  const meta = node.querySelector(".message-meta");
  if (meta && !meta.querySelector(".metric-pill-paused")) {
    meta.append(el("span", { class: "metric-pill metric-pill-paused", text: i18n.t("chat.stopped") }));
  }
}

async function resumePausedGeneration() {
  const paused = state.pausedGeneration;
  if (!paused || state.textGenerationInFlight) return;
  clearPausedGeneration();
  if (paused.convId !== state.activeConvId || !paused.node.isConnected) return;

  // Render exactly the turns persisted by the backend, including the continuation request.
  const content = i18n.t("chat.continuation_instruction");
  const streamMsgObj = { role: "assistant", content: "…" };
  const assistantEl = buildMessageElement(streamMsgObj);
  $("chat-messages").append(buildMessageElement({ role: "user", content }), assistantEl);
  await streamTextGeneration({
    convId: paused.convId, modelId: paused.modelId, sharedParams: paused.sharedParams,
    content, assistantEl, streamMsgObj, continueGenerationId: paused.jobId,
  });
}

const MAX_ATTACHMENT_CHARS = 60000;
const MAX_ATTACHMENTS = 8;
const MAX_IMAGE_SIDE = 1280;
const VIDEO_KEYFRAME_COUNT = 4;

function readFileAsText(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(`Nie udało się odczytać pliku: ${file.name}`));
    reader.readAsText(file);
  });
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(`Nie udało się odczytać pliku: ${file.name}`));
    reader.readAsDataURL(file);
  });
}

function compressImageFile(file, maxSide = MAX_IMAGE_SIDE) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        let w = img.naturalWidth || img.width || 1;
        let h = img.naturalHeight || img.height || 1;
        const scale = Math.min(1, maxSide / Math.max(w, h));
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        if (!ctx) throw new Error(i18n.t("chat.canvas_error"));
        ctx.drawImage(img, 0, 0, w, h);
        const keepPng = file.type === "image/png" && file.size < 250_000;
        const dataUrl = keepPng ? canvas.toDataURL("image/png") : canvas.toDataURL("image/jpeg", 0.85);
        resolve({ dataUrl, width: w, height: h });
      } catch (err) {
        reject(err);
      } finally {
        URL.revokeObjectURL(url);
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error(`Nie udało się zdekodować obrazu: ${file.name}`));
    };
    img.src = url;
  });
}

function extractVideoKeyframes(file, frameCount = VIDEO_KEYFRAME_COUNT) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.preload = "auto";
    video.src = url;

    const cleanup = () => {
      video.removeAttribute("src");
      video.load();
      URL.revokeObjectURL(url);
    };

    /** @param {number} t @returns {Promise<void>} */
    const seekTo = (t) =>
      new Promise((res, rej) => {
        if (video.readyState >= 2 && video.currentTime === t) {
          res();
          return;
        }
        const timeout = setTimeout(() => onErr(), 10000);
        const onSeeked = () => {
          clearTimeout(timeout);
          video.removeEventListener("seeked", onSeeked);
          video.removeEventListener("error", onErr);
          res();
        };
        const onErr = () => {
          clearTimeout(timeout);
          video.removeEventListener("seeked", onSeeked);
          video.removeEventListener("error", onErr);
          rej(new Error("Nie udało się odczytać klatki wideo"));
        };
        video.addEventListener("seeked", onSeeked, { once: true });
        video.addEventListener("error", onErr, { once: true });
        video.currentTime = Math.max(0, t);
      });

    video.addEventListener(
      "loadedmetadata",
      async () => {
        try {
          const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
          const rawW = video.videoWidth || 640;
          const rawH = video.videoHeight || 360;
          const scale = Math.min(1, 1024 / Math.max(rawW, rawH));
          const w = Math.max(1, Math.round(rawW * scale));
          const h = Math.max(1, Math.round(rawH * scale));
          const canvas = document.createElement("canvas");
          canvas.width = w;
          canvas.height = h;
          const ctx = canvas.getContext("2d");
          if (!ctx) throw new Error(i18n.t("chat.canvas_error"));

          const ratios =
            duration > 0.2
              ? Array.from({ length: frameCount }, (_, i) => (i + 0.5) / frameCount)
              : [0];
          const frames = [];
          for (const ratio of ratios) {
            const targetTime = duration > 0 ? Math.min(duration - 0.05, duration * ratio) : 0;
            await seekTo(Math.max(0, targetTime));
            ctx.drawImage(video, 0, 0, w, h);
            frames.push(canvas.toDataURL("image/jpeg", 0.8));
          }
          cleanup();
          resolve({ frames, duration, width: rawW, height: rawH });
        } catch (err) {
          cleanup();
          reject(err);
        }
      },
      { once: true }
    );
    video.addEventListener(
      "error",
      () => {
        cleanup();
        reject(new Error(`Nie udało się odczytać wideo: ${file.name}`));
      },
      { once: true }
    );
  });
}

function classifyAttachmentFile(file) {
  const mime = (file.type || "").toLowerCase();
  const name = (file.name || "").toLowerCase();
  if (mime.startsWith("image/") || /\.(png|jpe?g|webp|gif|bmp|avif)$/.test(name)) return "image";
  if (mime.startsWith("video/") || /\.(mp4|webm|mov|mkv|ogg|m4v)$/.test(name)) return "video";
  if (mime === "application/pdf" || name.endsWith(".pdf")) return "pdf";
  return "text";
}

function renderAttachmentsStrip() {
  const strip = $("chat-attachments-strip");
  if (!strip) return;
  strip.textContent = "";
  if (!state.pendingAttachments.length) {
    strip.hidden = true;
    updateContextRing();
    return;
  }
  strip.hidden = false;
  for (const att of state.pendingAttachments) {
    const ext = (att.name.split(".").pop() || att.kind).toUpperCase().slice(0, 4);
    const thumbEl = att.thumbUrl
      ? el("img", { class: "attachment-thumb", src: att.thumbUrl, alt: att.name })
      : el("span", { class: "attachment-badge", text: ext });
    let sub = formatBytes(att.size);
    if (att.status === "processing") {
      sub = i18n.t("chat.attach_processing");
    } else if (att.status === "error") {
      sub = att.error || "Błąd";
    } else if (att.kind === "video" && att.images?.length) {
      sub = `${formatDurationShort(att.duration || 0)} · ${i18n.t("chat.attach_video_frames", { count: att.images.length })}`;
    } else if (att.kind === "pdf" && att.pages) {
      sub = `${att.pages} str. · ${formatBytes(att.size)}`;
    } else if (att.kind === "image" && att.width && att.height) {
      sub = `${att.width}×${att.height} · ${formatBytes(att.size)}`;
    } else if (att.text) {
      sub = `${formatBytes(att.size)}${att.truncated ? " · skrócono" : ""}`;
    }
    const removeBtn = el("button", {
      type: "button",
      class: "attachment-remove-btn",
      text: "×",
      title: "Usuń załącznik",
      "aria-label": `Usuń ${att.name}`,
    });
    removeBtn.addEventListener("click", () => {
      state.pendingAttachments = state.pendingAttachments.filter((a) => a.id !== att.id);
      renderAttachmentsStrip();
    });
    const chip = el(
      "div",
      {
        class: `attachment-chip${att.status === "error" ? " is-error" : ""}`,
        role: "listitem",
        title: att.name,
      },
      [
        thumbEl,
        el("div", { class: "attachment-meta" }, [
          el("span", { class: "attachment-name", text: att.name }),
          el("span", { class: "attachment-sub", text: sub }),
        ]),
        removeBtn,
      ]
    );
    strip.append(chip);
  }
  updateContextRing();
}

async function processAttachedFiles(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;
  for (const file of files) {
    if (state.pendingAttachments.length >= MAX_ATTACHMENTS) {
      toast(i18n.t("chat.attach_limit"), "warning");
      break;
    }
    const kind = classifyAttachmentFile(file);
    /** @type {Attachment} */
    const entry = {
      id: `att-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      kind,
      name: file.name || (kind === "image" ? `screenshot-${Date.now()}.png` : "file.txt"),
      size: file.size || 0,
      mime: file.type || "",
      status: "processing",
      text: "",
      images: [],
      thumbUrl: null,
    };
    state.pendingAttachments.push(entry);
    renderAttachmentsStrip();

    try {
      if (kind === "image") {
        const { dataUrl, width, height } = await compressImageFile(file);
        entry.images = [dataUrl];
        entry.thumbUrl = dataUrl;
        entry.width = width;
        entry.height = height;
        entry.status = "ready";
      } else if (kind === "video") {
        const { frames, duration, width, height } = await extractVideoKeyframes(file);
        entry.images = frames;
        entry.thumbUrl = frames[0] || null;
        entry.duration = duration;
        entry.width = width;
        entry.height = height;
        entry.status = "ready";
      } else if (kind === "pdf") {
        const dataUrl = await readFileAsDataUrl(file);
        const extracted = await api.extractAttachment({
          filename: entry.name,
          content_type: entry.mime || "application/pdf",
          data_base64: dataUrl,
        });
        entry.text = extracted.text || "";
        entry.truncated = Boolean(extracted.truncated);
        entry.pages = extracted.pages || null;
        entry.status = "ready";
        if (extracted.warning) {
          toast(`${entry.name}: ${extracted.warning}`, "warning");
        }
      } else {
        const raw = await readFileAsText(file);
        entry.truncated = raw.length > MAX_ATTACHMENT_CHARS;
        entry.text = entry.truncated ? raw.slice(0, MAX_ATTACHMENT_CHARS) : raw;
        entry.status = "ready";
      }
    } catch (err) {
      entry.status = "error";
      entry.error = err?.message || "Błąd odczytu";
      toast(`${entry.name}: ${entry.error}`, "error");
    }
    renderAttachmentsStrip();
  }
}

function composeAttachmentSubmission(rawPrompt, attachments) {
  const blocks = [];
  const images = [];
  for (const att of attachments) {
    if (att.status !== "ready") continue;
    if ((att.kind === "text" || att.kind === "pdf") && att.text) {
      const truncNote = att.truncated ? "\n[truncated at 60,000 chars]" : "";
      const safeName = att.name.replace(/"/g, "'");
      blocks.push(`<attached_file name="${safeName}">\n${att.text}${truncNote}\n</attached_file>`);
    } else if (att.kind === "video") {
      const safeName = att.name.replace(/"/g, "'");
      const dur = formatDurationShort(att.duration || 0);
      const res = att.width && att.height ? `${att.width}x${att.height}` : "unknown";
      const count = att.images?.length || 0;
      blocks.push(
        `<attached_video name="${safeName}" duration="${dur}" resolution="${res}" keyframes="${count}" />`
      );
      for (const frame of att.images || []) {
        if (images.length < 16) images.push(frame);
      }
    } else if (att.kind === "image") {
      for (const img of att.images || []) {
        if (images.length < 16) images.push(img);
      }
    }
  }
  const promptText = rawPrompt || (attachments.length ? i18n.t("chat.attach_default_prompt") : "");
  const content = blocks.length ? `${blocks.join("\n\n")}\n\n${promptText}` : promptText;
  return { content, images, promptText };
}

async function handleChatSubmit(e) {
  e.preventDefault();
  const input = $("chat-input");
  const rawPrompt = input.value.trim();
  const hasAttachments = state.pendingAttachments.length > 0;
  if (!rawPrompt && !hasAttachments) return;

  if (state.pendingAttachments.some((a) => a.status === "processing")) {
    toast(i18n.t("chat.attach_wait"), "warning");
    return;
  }

  const modelId = $("chat-model-select").value;
  if (!modelId) {
    toast(i18n.t("chat.select_model_first"), "error");
    return;
  }

  const readyAttachments = state.pendingAttachments.filter((a) => a.status === "ready");
  if (!rawPrompt && !readyAttachments.length) {
    toast("Usuń błędne załączniki lub wpisz wiadomość", "error");
    return;
  }

  const { content, images, promptText } = composeAttachmentSubmission(rawPrompt, readyAttachments);
  clearPausedGeneration();
  const titleSeed = rawPrompt || readyAttachments[0]?.name || promptText;
  const autoTitle = state.localPrefs.autoTitle ? generateAutoTitle(titleSeed) : "";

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

  const conversationId = state.activeConvId;
  if (!conversationId) return;
  state.pendingAttachments = [];
  renderAttachmentsStrip();
  const mode = $("chat-mode-select").value;
  input.value = "";
  input.style.height = "auto";

  const box = $("chat-messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();

  box.append(buildMessageElement({ role: "user", content, images }));

  const activeConv = state.conversations.find((c) => c.id === state.activeConvId);
  const activeModel = state.textModels.find((m) => m.id === modelId);
  const maxLayers = getModelMaxLayers(activeModel);
  const rt = state.chatRuntime;
  const effectiveSystemPrompt = getEffectiveSystemPrompt().trim();
  const effectiveLayers =
    rt.gpu_offload_mode === "cpu" ? 0 : Number(rt.gpu_layers) >= maxLayers ? 99 : Number(rt.gpu_layers);
  const effectiveThreads =
    rt.threads != null && Number(rt.threads) >= 1 ? Math.min(32, Math.round(Number(rt.threads))) : null;
  const specFields = resolveSpecRequestFields(rt.spec_mode || "auto", activeModel);
  let effectiveEnableMmproj = hasCompanionMmproj(activeModel)
    ? Boolean(rt.enable_mmproj)
    : null;
  const needsVisionAutoEnable =
    images.length > 0 && hasCompanionMmproj(activeModel) && effectiveEnableMmproj === false;
  if (needsVisionAutoEnable) {
    effectiveEnableMmproj = true;
    state.chatRuntime.enable_mmproj = true;
    if ($("rt-enable-mmproj")) $("rt-enable-mmproj").checked = true;
    saveRuntimeForModel(modelId, state.chatRuntime);
    updateModelPill();
  }
  const sharedParams = {
    ...(activeModel?.parameters || {}),
    ...(activeConv?.parameters || {}),
    ...offloadSettings(activeModel, rt.gpu_offload_mode, effectiveLayers),
    threads: effectiveThreads,
    context_size: Number(rt.context_size) || 4096,
    cache_type_k: rt.cache_type_k || "f16",
    cache_type_v: rt.cache_type_v || "f16",
    ...(rt.kv_offload === false ? { kv_offload: false } : {}),
    ...(rt.rope_scaling && rt.rope_scaling !== "auto" ? { rope_scaling: rt.rope_scaling } : { rope_scaling: "auto" }),
    flash_attention: rt.flash_attention !== false,
    ...(effectiveEnableMmproj !== null ? { enable_mmproj: effectiveEnableMmproj } : {}),
    ...specFields,
    temperature: Number(rt.temperature),
    top_p: Number(rt.top_p ?? 0.9),
    min_p: rt.min_p != null ? Number(rt.min_p) : null,
    repeat_penalty: Number(rt.repeat_penalty ?? 1.05),
    thinking: Boolean(state.thinkingEnabled),
    enable_thinking: Boolean(state.thinkingEnabled),
    max_tokens: null,
    system_prompt: effectiveSystemPrompt,
  };

  if (needsVisionAutoEnable) {
    toast(i18n.t("chat.vision_auto_enabling"), "info");
    try {
      await api.loadTextModel(modelId, sharedParams);
      refreshEngineDiagnostics();
    } catch (err) {
      toast(err?.message || "Failed to reload model with Vision (mmproj)", "warning");
    }
  }

  if (mode === "agent") {
    try {
      await api.saveAgentSettings(conversationId, {
        mode: "agent",
        access_mode: state.agentAccessMode || "restricted",
        max_steps: Number($("agent-max-steps")?.value) || null,
        protocol: $("agent-protocol").value || "auto",
        web_access: Boolean(state.internetEnabled),
      });
      const run = await api.submitAgentRun(conversationId, {
        content,
        model_id: modelId,
        parameters: sharedParams,
        ...(images.length ? { images } : {}),
      });
      const queuedMsg = i18n.t("agents.run_queued", { id: run.id.slice(0, 8) });
      toast(queuedMsg, "success");
      const agentMsgObj = {
        role: "assistant",
        content: queuedMsg,
      };
      const assistantEl = buildMessageElement(agentMsgObj);
      box.append(assistantEl);
      box.scrollTop = box.scrollHeight;
      trackAgentRunInline(conversationId, run.id, assistantEl, sharedParams, agentMsgObj);
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  const datePrefix = `Current local date/time: ${new Date().toLocaleString()}`;
  sharedParams.system_prompt = sharedParams.system_prompt
    ? `${datePrefix}\n\n${sharedParams.system_prompt}`
    : datePrefix;

  const streamMsgObj = {
    role: "assistant",
    content: state.internetEnabled ? i18n.t("chat.web_searching") : "…",
    model_name: activeModel?.name || "",
  };
  const assistantEl = buildMessageElement(streamMsgObj);
  box.append(assistantEl);
  state.autoScrollPinned = true;
  if ($("btn-scroll-bottom")) $("btn-scroll-bottom").hidden = true;
  box.scrollTop = box.scrollHeight;

  if (state.internetEnabled) {
    try {
      const searchQuery = (rawPrompt || promptText).slice(0, 240);
      const searchResp = await api.webSearch(searchQuery, 5, { timeoutMs: 15000 });
      const results = Array.isArray(searchResp?.results) ? searchResp.results : [];
      if (results.length) {
        const formatted = results
          .map(
            (r, i) =>
              `${i + 1}. ${r.title || r.url}\n   URL: ${r.url}${r.snippet ? `\n   Snippet: ${r.snippet}` : ""}`
          )
          .join("\n");
        const webContext =
          "Use the following live web search results to ground your answer and cite relevant source URLs:\n" +
          formatted;
        sharedParams.system_prompt = sharedParams.system_prompt
          ? `${sharedParams.system_prompt}\n\n${webContext}`
          : webContext;
        const bubble = assistantEl.querySelector(".message-bubble");
        if (bubble) {
          const sourcesDetails = el("details", { class: "web-sources-block" }, [
            el("summary", { text: i18n.t("chat.web_sources", { count: results.length }) }),
            el(
              "ol",
              { class: "web-sources-list" },
              results.map((r) =>
                el("li", {}, [
                  el("a", {
                    href: r.url,
                    target: "_blank",
                    rel: "noopener noreferrer",
                    text: r.title || r.url,
                  }),
                ])
              )
            ),
          ]);
          assistantEl.insertBefore(sourcesDetails, bubble);
          bubble.textContent = "…";
        }
      } else {
        toast(i18n.t("chat.web_search_empty"), "info");
        const bubble = assistantEl.querySelector(".message-bubble");
        if (bubble) bubble.textContent = "…";
      }
    } catch (err) {
      const detail = err?.name === "AbortError" ? "timeout" : err?.message;
      toast(
        detail ? `${i18n.t("chat.web_search_failed")} (${detail})` : i18n.t("chat.web_search_failed"),
        "warning"
      );
      const bubble = assistantEl.querySelector(".message-bubble");
      if (bubble) bubble.textContent = "…";
    }
  }

  if (conversationId !== state.activeConvId) return;
  await streamTextGeneration({
    convId: conversationId,
    modelId,
    content,
    sharedParams,
    assistantEl,
    streamMsgObj,
    images,
  });
}

async function forceStopAndResetGeneration({ notify = true, allWhenIdle = false } = {}) {
  const jobId = state.activeTextJobId;
  const agentRunId = state.activeAgentRunId;

  if (!jobId && state.activeTextSubmitAbort && state.activeStreamContext) {
    // The POST may already be committed. Wait for its ID to cancel just that job.
    state.activeStreamContext.stopOnSubmit = true;
    return;
  }
  if (!jobId && !agentRunId && !allWhenIdle) return;

  // Immediately abort client-side streams and release the controls.
  state.pausingGeneration = false;
  state.textGenerationInFlight = false;
  if (state.activeTextSubmitAbort) {
    state.activeTextSubmitAbort.abort();
    state.activeTextSubmitAbort = null;
  }
  if (state.activeTextStreamAbort) {
    state.activeTextStreamAbort.abort();
    state.activeTextStreamAbort = null;
  }
  if (state.streamRaf) {
    cancelAnimationFrame(state.streamRaf);
    state.streamRaf = 0;
  }
  state.activeTextJobId = null;
  state.streamPending = null;
  state.streamNode = null;
  state.streamMsgObj = null;
  state.activeStreamContext = null;
  clearPausedGeneration();
  syncComposerActionButtons();

  if (agentRunId) {
    stopAgentPolling();
    try {
      await api.cancelAgentRun(agentRunId);
    } catch {
      // Ignore if already finished
    }
    if (notify) toast(i18n.t("agents.run_cancelled"));
    refreshEngineDiagnostics();
    return;
  }

  try {
    if (jobId) {
      await api.cancelGeneration(jobId);
    } else if (allWhenIdle) {
      await api.cancelActiveGenerations();
    }
  } catch (error) {
    toast(error instanceof Error ? error.message : String(error), "error");
    return;
  }
  if (notify) toast(i18n.t("chat.cancelled"));
  refreshVramStatus();
  refreshEngineDiagnostics();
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
    if (state.lastTerminalImageJobId === job.id) return;
    state.lastTerminalImageJobId = job.id;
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
  if ($("btn-img-generate").disabled) return;
  const modelId = $("img-model-select").value;
  const prompt = $("img-prompt").value.trim();
  if (!modelId) {
    toast(i18n.t("images.select_model_error"), "error");
    return;
  }
  if (!prompt) return;

  const rawImgSeed = ($("img-seed").value || "").trim();
  const parsedImgSeed = rawImgSeed === "" || Number.isNaN(Number(rawImgSeed)) ? -1 : Number(rawImgSeed);
  const payload = {
    model_id: modelId,
    prompt,
    negative_prompt: $("img-negative").value.trim(),
    width: Number($("img-width").value) || 512,
    height: Number($("img-height").value) || 512,
    steps: Number($("img-steps").value) || 20,
    cfg_scale: Number($("img-cfg").value) || 7.0,
    seed: parsedImgSeed,
    sampler: $("img-sampler").value || "euler_a",
    vae_tiling: $("img-vae-tiling").checked,
    clip_on_cpu: $("img-clip-cpu").checked,
    offload_to_cpu: $("img-offload-cpu").checked,
    device: $("img-device").value || "auto",
  };

  $("btn-img-generate").disabled = true;
  try {
    const job = await api.submitImageGeneration(payload);
    state.lastTerminalImageJobId = null;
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
      state.activeImageJobId = null;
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

/* ---------- Video Studio View ---------- */

function updateVideoReadout() {
  const w = Number($("video-width")?.value) || 512;
  const h = Number($("video-height")?.value) || 320;
  const fps = Math.max(1, Number($("video-fps")?.value) || 12);
  const frames = Math.max(1, Number($("video-frames")?.value) || 25);
  const sec = (frames / fps).toFixed(1);
  const readout = $("video-res-readout");
  if (readout) {
    readout.textContent = i18n.t("videos.selected_spec", { w, h, fps, frames, sec });
  }
  const wrap = $("video-presets");
  if (wrap) {
    for (const btn of wrap.querySelectorAll(".preset-btn")) {
      const match =
        Number(btn.dataset.presetW) === w &&
        Number(btn.dataset.presetH) === h &&
        Number(btn.dataset.presetFps) === fps &&
        Number(btn.dataset.presetFrames) === frames;
      btn.classList.toggle("active", match);
    }
  }
}

function renderVideoPresets(presets) {
  const wrap = $("video-presets");
  if (!wrap) return;
  wrap.textContent = "";
  for (const p of presets || []) {
    const tierKey =
      p.vram_tier === "8gb_max"
        ? "videos.tier_8gb_max"
        : p.vram_tier === "balanced"
          ? "videos.tier_balanced"
          : "videos.tier_low";
    const btn = el(
      "button",
      {
        type: "button",
        class: "preset-btn",
        "data-preset-id": p.id,
        "data-preset-w": String(p.width),
        "data-preset-h": String(p.height),
        "data-preset-fps": String(p.fps),
        "data-preset-frames": String(p.num_frames),
        onclick: () => {
          $("video-width").value = String(p.width);
          $("video-height").value = String(p.height);
          $("video-fps").value = String(p.fps);
          $("video-frames").value = String(p.num_frames);
          $("video-steps").value = String(p.recommended_steps);
          $("video-steps-val").textContent = String(p.recommended_steps);
          $("video-offload-cpu").checked = Boolean(p.recommended_offload_to_cpu);
          $("video-clip-cpu").checked = Boolean(p.recommended_clip_on_cpu);
          $("video-vae-tiling").checked = Boolean(p.recommended_vae_tiling);
          updateVideoReadout();
        },
      },
      [
        el("span", { class: "preset-dims", text: `${p.width} × ${p.height}` }),
        el("span", {
          class: "preset-tier",
          text: `${p.fps} fps · ${p.num_frames}f · ${i18n.t(tierKey)}`,
        }),
      ]
    );
    wrap.append(btn);
  }
  updateVideoReadout();
}

function renderVideoProgress(job) {
  const card = $("video-progress-card");
  if (!card) return;
  if (!job) {
    card.hidden = true;
    return;
  }
  const terminal = ["completed", "cancelled", "failed", "interrupted"].includes(job.state);
  card.hidden = false;

  let statusText;
  if (job.state === "failed") {
    statusText = i18n.t("videos.state_failed", { code: job.error_code || "error" });
  } else if (job.state === "queued") {
    statusText = i18n.t("videos.state_queued");
  } else if (job.state === "running") {
    const phaseKey = `videos.phase_${job.phase || "rendering"}`;
    statusText = i18n.t(phaseKey);
  } else {
    statusText = i18n.t(`videos.state_${job.state}`);
  }
  $("video-progress-status").textContent = statusText;

  const pct = Math.max(0, Math.min(1, Number(job.progress || 0)));
  const pctInt = Math.round(pct * 100);
  const step = Number(job.current_step || 0);
  const steps = Number(job.total_steps || job.parameters?.steps || 0);
  const frame = Number(job.current_frame || 0);
  const frames = Number(job.total_frames || job.parameters?.num_frames || 0);
  const elapsed = Number(job.elapsed_seconds || 0);

  $("video-progress-bar").style.transform = `scaleX(${pct})`;
  $("video-progress-aria").setAttribute("aria-valuenow", String(pctInt));
  $("video-progress-metrics").textContent = i18n.t("videos.metrics_progress", {
    step,
    steps,
    frame,
    frames,
    pct: pctInt,
    elapsed: elapsed.toFixed(1),
  });
  $("video-progress-resources").textContent = i18n.t("videos.resources_summary", {
    vram: job.peak_vram_bytes != null ? formatBytes(job.peak_vram_bytes) : "—",
    ram: job.peak_ram_bytes != null ? formatBytes(job.peak_ram_bytes) : "—",
  });

  $("btn-video-cancel").hidden = terminal;
  $("btn-video-generate").disabled = !terminal;

  if (terminal) {
    if (state.lastTerminalVideoJobId === job.id) return;
    state.lastTerminalVideoJobId = job.id;
    state.activeVideoJobId = null;
    if (job.state === "completed") {
      playCompletionChime();
      toast(
        i18n.t("videos.completed_toast", {
          sec: Number(job.total_seconds || job.elapsed_seconds).toFixed(1),
        }),
        "success"
      );
      setTimeout(() => {
        if (!state.activeVideoJobId) card.hidden = true;
      }, 2600);
      loadVideoGallery();
    } else if (job.state === "failed") {
      toast(i18n.t("videos.state_failed", { code: job.error_code || "unknown" }), "error");
    } else if (job.state === "cancelled") {
      toast(i18n.t("videos.cancelled_toast"));
      card.hidden = true;
    }
    refreshVramStatus();
  }
}

async function handleVideoSubmit(e) {
  e.preventDefault();
  if ($("btn-video-generate").disabled) return;
  const prompt = $("video-prompt").value.trim();
  if (!prompt) return;

  const backendId = $("video-backend-select").value || null;
  const modelId = $("video-model-input").value.trim() || null;
  const rawVidSeed = ($("video-seed").value || "").trim();
  const parsedVidSeed = rawVidSeed === "" || Number.isNaN(Number(rawVidSeed)) ? -1 : Number(rawVidSeed);
  const payload = {
    prompt,
    negative_prompt: $("video-negative").value.trim(),
    width: Number($("video-width").value) || 512,
    height: Number($("video-height").value) || 320,
    fps: Number($("video-fps").value) || 12,
    num_frames: Number($("video-frames").value) || 25,
    steps: Number($("video-steps").value) || 20,
    cfg_scale: Number($("video-cfg").value) || 6.0,
    seed: parsedVidSeed,
    device: $("video-device").value || "auto",
    crf: Number($("video-crf").value) || 23,
    offload_to_cpu: $("video-offload-cpu").checked,
    clip_on_cpu: $("video-clip-cpu").checked,
    vae_tiling: $("video-vae-tiling").checked,
    low_vram: $("video-low-vram").checked,
  };
  if (backendId) payload.backend_id = backendId;
  if (modelId) payload.model_id = modelId;

  $("btn-video-generate").disabled = true;
  try {
    const job = await api.submitVideoGeneration(payload);
    state.lastTerminalVideoJobId = null;
    state.activeVideoJobId = job.id;
    renderVideoProgress(job);

    if (state.activeVideoStreamAbort) state.activeVideoStreamAbort.abort();
    const controller = new AbortController();
    state.activeVideoStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/videos/generations/${encodeURIComponent(job.id)}/stream`,
      (snap) => renderVideoProgress(snap),
      controller.signal
    );
  } catch (err) {
    if (err.name !== "AbortError") {
      toast(err.message, "error");
      state.activeVideoJobId = null;
      $("btn-video-generate").disabled = false;
    }
  }
}

async function loadVideoGallery() {
  const searchEl = $("video-gallery-search");
  const grid = $("video-gallery-grid");
  if (!grid) return;
  const query = searchEl ? searchEl.value.trim() : "";
  try {
    const items = await api.listVideoGallery(query);
    state.videoGallery = items;
    $("video-gallery-count").textContent =
      items.length === 0
        ? i18n.t("videos.gallery_count_zero")
        : items.length === 1
          ? i18n.t("videos.gallery_count_one")
          : i18n.t("videos.gallery_count_many", { count: items.length });
    grid.textContent = "";
    if (!items.length) {
      grid.append(
        el("div", { class: "empty-state" }, [
          el("p", {
            text: query ? i18n.t("videos.gallery_empty_search") : i18n.t("videos.gallery_empty"),
          }),
        ])
      );
      return;
    }
    for (const item of items) {
      const player = el("video", {
        class: "video-gallery-player",
        controls: "controls",
        playsinline: "playsinline",
        preload: "metadata",
      });
      const dlLink = el("a", {
        class: "btn btn-xs btn-ghost",
        href: `${item.url}?download=true`,
        download: item.filename,
        text: i18n.t("videos.download_mp4"),
      });
      api.resolveMediaSrc(item.url).then((src) => {
        player.src = src;
        if (api.getToken()) dlLink.href = src;
      });
      const memParts = [];
      if (item.peak_vram_bytes != null) memParts.push(`VRAM ${formatBytes(item.peak_vram_bytes)}`);
      if (item.peak_ram_bytes != null) memParts.push(`RAM ${formatBytes(item.peak_ram_bytes)}`);
      const metaText = [
        `${item.width}×${item.height}`,
        `${item.fps} fps`,
        `${item.num_frames}f`,
        item.total_seconds != null ? `${item.total_seconds}s` : null,
        `#${item.seed}`,
        item.backend_id,
        ...memParts,
      ]
        .filter(Boolean)
        .join(" · ");

      const card = el("div", { class: "video-gallery-item" }, [
        player,
        el("div", { class: "gallery-caption" }, [
          el("span", { class: "gallery-prompt", text: item.prompt }),
          el("span", { class: "gallery-meta", text: metaText }),
          el("div", { class: "video-gallery-actions" }, [
            dlLink,
            el("button", {
              type: "button",
              class: "btn btn-xs btn-ghost",
              text: i18n.t("videos.reuse_params"),
              onclick: () => {
                $("video-prompt").value = item.prompt;
                $("video-negative").value = item.negative_prompt || "";
                $("video-width").value = String(item.width);
                $("video-height").value = String(item.height);
                $("video-fps").value = String(item.fps);
                $("video-frames").value = String(item.num_frames);
                $("video-steps").value = String(item.steps);
                $("video-steps-val").textContent = String(item.steps);
                $("video-cfg").value = String(item.cfg_scale);
                $("video-cfg-val").textContent = Number(item.cfg_scale).toFixed(1);
                $("video-seed").value = String(item.seed);
                $("video-offload-cpu").checked = Boolean(item.offload_to_cpu);
                $("video-clip-cpu").checked = Boolean(item.clip_on_cpu);
                $("video-vae-tiling").checked = Boolean(item.vae_tiling);
                $("video-low-vram").checked = Boolean(item.low_vram);
                updateVideoReadout();
                toast(i18n.t("videos.reused_toast"), "success");
              },
            }),
            el("button", {
              type: "button",
              class: "btn btn-xs btn-ghost btn-danger-text",
              text: i18n.t("videos.delete"),
              onclick: async () => {
                try {
                  await api.deleteGalleryVideo(item.id);
                  api.revokeMediaSrc(item.url);
                  toast(i18n.t("videos.deleted_toast"));
                  loadVideoGallery();
                } catch (err) {
                  toast(err.message, "error");
                }
              },
            }),
          ]),
        ]),
      ]);
      grid.append(card);
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function refreshVideosView() {
  try {
    const info = await api.videoBackends();
    state.videoBackendsInfo = info;

    const available = (info.backends || []).filter((b) => b.available);
    const sub = $("video-engine-subtitle");
    if (sub) {
      sub.textContent = available.length
        ? i18n.t("videos.backend_ready", {
            count: available.length,
            name: info.default_backend || available[0].id,
          })
        : i18n.t("videos.backend_missing");
    }

    const ffBadge = $("video-ffmpeg-badge");
    if (ffBadge) {
      ffBadge.textContent = info.ffmpeg_available
        ? i18n.t("videos.ffmpeg_ok")
        : i18n.t("videos.ffmpeg_missing");
      ffBadge.className = info.ffmpeg_available ? "badge badge-active" : "badge badge-idle";
    }

    const sel = $("video-backend-select");
    if (sel) {
      const prev = sel.value;
      sel.textContent = "";
      if (available.length) {
        sel.append(
          el("option", {
            value: "",
            text: i18n.t("videos.backend_auto", { name: info.default_backend || available[0].id }),
          })
        );
      }
      for (const b of info.backends || []) {
        const modeTag = b.uses_local_gpu
          ? i18n.t("videos.backend_local_gpu")
          : i18n.t("videos.backend_external");
        const statusTag = b.available ? "ready" : b.error_code || "unavailable";
        sel.append(
          el("option", {
            value: b.id,
            text: `${b.id} (${modeTag} · ${statusTag})`,
          })
        );
      }
      if (!info.backends?.length) {
        sel.append(el("option", { value: "", text: i18n.t("videos.backend_none") }));
      } else if (prev && info.backends.some((b) => b.id === prev)) {
        sel.value = prev;
      }
    }

    renderVideoPresets(info.presets);
    await Promise.all([loadVideoGallery(), refreshVramStatus()]);
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- Audio Studio (TTS, SFX, Music) ---------- */

function autoResizeAudioTextarea(elRef, { minPx = 44, focusMinPx = 92, maxPx = 220 } = {}) {
  if (!elRef) return;
  const isFocused = document.activeElement === elRef;
  const floor = isFocused ? focusMinPx : minPx;
  elRef.style.height = "auto";
  const next = Math.min(maxPx, Math.max(floor, elRef.scrollHeight));
  elRef.style.height = `${next}px`;
}

function updateAudioReadout() {
  const readout = $("audio-spec-readout");
  if (!readout) return;
  const mode = state.audioMode || "tts";
  const fmt = ($("audio-format")?.value || "wav").toUpperCase();
  if (mode === "tts") {
    const speed = Number($("audio-speed")?.value || 1.0).toFixed(2);
    readout.textContent = `TTS · ${fmt} · ${speed}x`;
  } else if (mode === "sfx") {
    const dur = Number($("audio-duration")?.value || 5.0).toFixed(1);
    readout.textContent = `SFX · ${dur}s · ${fmt}`;
  } else {
    const dur = Number($("audio-duration")?.value || 15.0).toFixed(1);
    const bpm = $("audio-bpm")?.value?.trim();
    readout.textContent = bpm ? `MUSIC · ${dur}s · ${bpm} BPM · ${fmt}` : `MUSIC · ${dur}s · ${fmt}`;
  }
}

function syncAudioModes() {
  const info = state.audioCapabilities;
  if (!info) return;
  const select = $("audio-backend-select");
  const eligible = info.backends.filter((b) =>
    b.available && (!b.supported_modes || b.supported_modes.includes(state.audioMode))
  );
  const auto = eligible.find((b) => b.id === info.default_backend) || eligible[0];
  const selected = select.value ? eligible.find((b) => b.id === select.value) : auto;
  for (const option of select.options) {
    option.disabled = option.value ? !eligible.some((b) => b.id === option.value) : !auto;
    if (!option.value && auto) option.textContent = i18n.t("audio.backend_auto", { name: auto.id });
  }
  // An explicit choice stays selected. Never switch to a remote service on a mode change.
  const button = $("btn-audio-generate");
  button.disabled = Boolean(state.activeAudioJobId || state.audioSubmitting || !selected);
  button.title = selected ? "" : i18n.t("chat.audio_unsupported");
  if (info.backends.some((b) => b.available)) {
    $("audio-engine-subtitle").textContent = selected
      ? i18n.t("audio.backend_ready", { count: eligible.length, name: selected.id })
      : i18n.t("chat.audio_unsupported");
  }
  return selected;
}

function setAudioMode(mode) {
  const normalized = ["tts", "sfx", "music"].includes(mode) ? mode : "tts";
  const prevMode = state.audioMode;
  state.audioMode = normalized;
  syncAudioExtPanelVisibility();
  if ($("audio-mode-select")) $("audio-mode-select").value = normalized;
  for (const btn of document.querySelectorAll("#audio-mode-switcher .mode-seg-btn")) {
    const active = btn.dataset.audioMode === normalized;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }
  const ttsFields = $("audio-tts-fields");
  const genFields = $("audio-gen-fields");
  if (ttsFields) ttsFields.hidden = normalized !== "tts";
  if (genFields) genFields.hidden = normalized === "tts";
  if ($("audio-bpm-field")) $("audio-bpm-field").hidden = normalized !== "music";

  // Ensure Music mode uses a sensible 15.0s default unless the user explicitly changed duration
  const durInput = $("audio-duration");
  if (durInput && prevMode !== normalized && !state.audioDurationUserEdited) {
    const cur = Number(durInput.value || 0);
    if (normalized === "music" && cur <= 5.0) {
      durInput.value = "15";
      if ($("audio-duration-val")) $("audio-duration-val").textContent = "15.0";
    } else if (normalized === "sfx" && cur >= 15.0) {
      durInput.value = "5";
      if ($("audio-duration-val")) $("audio-duration-val").textContent = "5.0";
    }
  }

  const labelEl = $("audio-prompt-label");
  const promptEl = $("audio-prompt");
  if (labelEl) labelEl.textContent = i18n.t(`audio.prompt_${normalized}_label`);
  if (promptEl) promptEl.placeholder = i18n.t(`audio.prompt_${normalized}_placeholder`);

  updateAudioReadout();
}

function buildFallbackWaveformPeaks(seedKey, barCount = 72) {
  let h = 2166136261;
  const src = String(seedKey || "omnicore-audio");
  for (let i = 0; i < src.length; i += 1) {
    h ^= src.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  const peaks = [];
  for (let i = 0; i < barCount; i += 1) {
    h = Math.imul(h ^ (i + 17), 2246822519) >>> 0;
    const envelope = Math.sin(((i + 1) / (barCount + 1)) * Math.PI);
    const val = 0.18 + ((h % 1000) / 1000) * 0.75 * (0.45 + 0.55 * envelope);
    peaks.push(Math.max(0.12, Math.min(1.0, val)));
  }
  return peaks;
}

function drawAudioWaveform(peaks, progressFrac = 0) {
  const canvas = $("audio-waveform-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  const bars = Array.isArray(peaks) && peaks.length ? peaks : buildFallbackWaveformPeaks("default");
  const gap = 2;
  const barW = Math.max(2, (w - gap * (bars.length - 1)) / bars.length);
  const playedCount = Math.round(Math.max(0, Math.min(1, progressFrac)) * bars.length);

  for (let i = 0; i < bars.length; i += 1) {
    const amp = Math.max(0.1, Math.min(1, bars[i]));
    const bh = Math.max(4, amp * (h - 10));
    const x = i * (barW + gap);
    const y = (h - bh) / 2;
    ctx.fillStyle = i < playedCount ? "#8b80f9" : "rgba(139, 128, 249, 0.34)";
    ctx.fillRect(x, y, barW, bh);
  }
}

async function decodeWaveformPeaks(srcUrl, fallbackKey, barCount = 72) {
  try {
    const resp = await fetch(srcUrl, { headers: srcUrl.startsWith("blob:") ? {} : api.headers() });
    if (!resp.ok) return buildFallbackWaveformPeaks(fallbackKey, barCount);
    const buf = await resp.arrayBuffer();
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return buildFallbackWaveformPeaks(fallbackKey, barCount);
    const audioCtx = new AudioCtx();
    try {
      const decoded = await audioCtx.decodeAudioData(buf.slice(0));
      const data = decoded.getChannelData(0);
      const step = Math.max(1, Math.floor(data.length / barCount));
      const peaks = [];
      let maxPeak = 0.001;
      for (let i = 0; i < barCount; i += 1) {
        let localMax = 0;
        const start = i * step;
        const end = Math.min(data.length, start + step);
        for (let j = start; j < end; j += 1) {
          const v = Math.abs(data[j]);
          if (v > localMax) localMax = v;
        }
        if (localMax > maxPeak) maxPeak = localMax;
        peaks.push(localMax);
      }
      return peaks.map((p) => Math.max(0.1, p / maxPeak));
    } finally {
      audioCtx.close().catch(() => {});
    }
  } catch {
    return buildFallbackWaveformPeaks(fallbackKey, barCount);
  }
}

function formatAudioMetaPills(job) {
  const pills = [
    el("span", { class: "badge badge-active", text: (job.mode || "tts").toUpperCase() }),
  ];
  if (job.output_format) {
    pills.push(el("span", { class: "mono-tag", text: job.output_format.toUpperCase() }));
  }
  if (job.duration_seconds != null) {
    pills.push(el("span", { class: "mono-tag", text: `${Number(job.duration_seconds).toFixed(2)}s` }));
  }
  if (job.sample_rate) {
    pills.push(el("span", { class: "mono-tag", text: `${Math.round(job.sample_rate / 1000 * 10) / 10} kHz` }));
  }
  if (job.channels) {
    pills.push(el("span", { class: "mono-tag", text: job.channels === 2 ? "Stereo" : "Mono" }));
  }
  if (job.backend_id) {
    pills.push(el("span", { class: "mono-tag", text: job.backend_id }));
  }
  if (job.postprocess_fallback) {
    pills.push(el("span", { class: "badge badge-idle", text: i18n.t("audio.fallback_badge") }));
  }
  return pills;
}

async function loadAudioInFeaturedPlayer(job) {
  const deck = $("audio-player-deck");
  const player = $("audio-featured-player");
  const dl = $("audio-featured-download");
  if (!deck || !player || !job || !job.audio_url) return;

  state.selectedAudioJobId = job.id;
  deck.hidden = false;
  $("audio-player-title").textContent = job.parameters?.prompt || job.output_filename || job.id;

  const badgeRow = $("audio-player-badges");
  badgeRow.textContent = "";
  for (const pill of formatAudioMetaPills(job)) badgeRow.append(pill);

  const src = await api.resolveMediaSrc(job.audio_url);
  player.src = src;
  if (dl) {
    dl.href = `${job.audio_url}?download=true`;
    dl.download = job.output_filename || `${job.id}.${job.output_format || "wav"}`;
    if (api.getToken()) {
      dl.href = src;
    }
  }
  state.audioWaveformPeaks = buildFallbackWaveformPeaks(job.id);
  drawAudioWaveform(state.audioWaveformPeaks, 0);
  const peaks = await decodeWaveformPeaks(src, job.id);
  if (state.selectedAudioJobId === job.id) {
    state.audioWaveformPeaks = peaks;
    const frac = player.duration ? player.currentTime / player.duration : 0;
    drawAudioWaveform(peaks, frac);
  }
}

function stopAudioElapsedTicker() {
  if (state.audioElapsedTimer) {
    clearInterval(state.audioElapsedTimer);
    state.audioElapsedTimer = null;
  }
}

function startAudioElapsedTicker() {
  stopAudioElapsedTicker();
  state.audioElapsedTimer = setInterval(() => {
    if (!state.activeAudioJobId || !state.audioLastJobSnapshot) {
      stopAudioElapsedTicker();
      return;
    }
    const snap = state.audioLastJobSnapshot;
    const elapsed = state.audioJobStartedClientAt
      ? Math.max(Number(snap.elapsed_seconds || 0), (Date.now() - state.audioJobStartedClientAt) / 1000)
      : Number(snap.elapsed_seconds || 0);
    const pct = Math.max(0, Math.min(1, Number(snap.progress || 0)));
    const metricsEl = $("audio-progress-metrics");
    if (!metricsEl) return;
    if (pct > 0) {
      metricsEl.textContent = i18n.t("audio.metrics_progress", {
        pct: Math.round(pct * 100),
        elapsed: elapsed.toFixed(1),
      });
    } else {
      const shortKey =
        snap.state === "queued"
          ? "audio.phase_short_queued"
          : snap.phase === "loading_model" || snap.phase === "switching_vram"
            ? "audio.phase_short_loading"
            : "audio.phase_short_working";
      metricsEl.textContent = i18n.t("audio.metrics_initializing", {
        phase: i18n.t(shortKey),
        elapsed: elapsed.toFixed(1),
      });
    }
  }, 500);
}

function renderAudioProgress(job) {
  const card = $("audio-progress-card");
  if (!card) return;
  if (!job) {
    stopAudioElapsedTicker();
    state.audioLastJobSnapshot = null;
    card.hidden = true;
    return;
  }
  const terminal = ["completed", "cancelled", "failed", "interrupted"].includes(job.state);
  state.audioLastJobSnapshot = job;
  card.hidden = false;

  let statusText;
  if (job.state === "failed") {
    statusText = i18n.t("audio.state_failed", { code: job.error_code || "error" });
    if (job.error_detail) {
      statusText = `${statusText} — ${job.error_detail}`;
    }
  } else if (job.state === "queued") {
    statusText = i18n.t("audio.state_queued");
  } else if (job.state === "running") {
    if (job.phase_detail) {
      statusText = job.phase_detail;
    } else {
      const phaseKey = `audio.phase_${job.phase || "loading_model"}`;
      statusText = i18n.t(phaseKey);
    }
  } else {
    statusText = i18n.t(`audio.state_${job.state}`);
  }
  $("audio-progress-status").textContent = statusText;

  const pct = Math.max(0, Math.min(1, Number(job.progress || 0)));
  const pctInt = Math.round(pct * 100);
  const clientElapsed =
    !terminal && state.audioJobStartedClientAt
      ? (Date.now() - state.audioJobStartedClientAt) / 1000
      : 0;
  const elapsed = Math.max(Number(job.elapsed_seconds || 0), clientElapsed);

  const bar = $("audio-progress-bar");
  const isIndeterminate = !terminal && pct <= 0;
  bar.classList.toggle("indeterminate", isIndeterminate);
  if (isIndeterminate) {
    bar.style.transform = "";
    $("audio-progress-aria").removeAttribute("aria-valuenow");
    const shortKey =
      job.state === "queued"
        ? "audio.phase_short_queued"
        : job.phase === "loading_model" || job.phase === "switching_vram"
          ? "audio.phase_short_loading"
          : "audio.phase_short_working";
    $("audio-progress-metrics").textContent = i18n.t("audio.metrics_initializing", {
      phase: i18n.t(shortKey),
      elapsed: elapsed.toFixed(1),
    });
  } else {
    bar.style.transform = `scaleX(${pct})`;
    $("audio-progress-aria").setAttribute("aria-valuenow", String(pctInt));
    $("audio-progress-metrics").textContent = i18n.t("audio.metrics_progress", {
      pct: pctInt,
      elapsed: elapsed.toFixed(1),
    });
  }

  $("audio-progress-resources").textContent = i18n.t("audio.resources_summary", {
    vram: job.peak_vram_bytes != null ? formatBytes(job.peak_vram_bytes) : "—",
    ram: job.peak_ram_bytes != null ? formatBytes(job.peak_ram_bytes) : "—",
  });

  $("btn-audio-cancel").hidden = terminal;
  if (!terminal) $("btn-audio-generate").disabled = true;

  if (!terminal) {
    if (!state.audioJobStartedClientAt) state.audioJobStartedClientAt = Date.now();
    if (!state.audioElapsedTimer) startAudioElapsedTicker();
  } else {
    if (state.lastTerminalAudioJobId === job.id) return;
    state.lastTerminalAudioJobId = job.id;
    stopAudioElapsedTicker();
    state.audioJobStartedClientAt = null;
    state.activeAudioJobId = null;
    syncAudioModes();
    if (job.state === "completed") {
      playCompletionChime();
      toast(
        i18n.t("audio.completed_toast", {
          sec: Number(job.total_seconds || job.elapsed_seconds).toFixed(1),
        }),
        "success"
      );
      setTimeout(() => {
        if (!state.activeAudioJobId) card.hidden = true;
      }, 2400);
      loadAudioInFeaturedPlayer(job);
      loadAudioHistory();
    } else if (job.state === "failed") {
      const failMsg = job.error_detail
        ? `${i18n.t("audio.state_failed", { code: job.error_code || "unknown" })}: ${job.error_detail}`
        : i18n.t("audio.state_failed", { code: job.error_code || "unknown" });
      toast(failMsg, "error");
      loadAudioHistory();
    } else if (job.state === "cancelled") {
      toast(i18n.t("audio.cancelled_toast"));
      card.hidden = true;
      loadAudioHistory();
    }
    refreshVramStatus();
  }
}

async function handleAudioSubmit(e) {
  e.preventDefault();
  if ($("btn-audio-generate").disabled) return;
  const prompt = $("audio-prompt").value.trim();
  if (!prompt) return;

  const mode = state.audioMode || "tts";
  const backendId = $("audio-backend-select").value || null;
  const modelId = $("audio-model-input").value.trim() || null;
  const sampleRateRaw = $("audio-sample-rate").value;
  const channelsRaw = $("audio-channels").value;
  const bpmRaw = $("audio-bpm").value.trim();
  const rawAudioSeed = ($("audio-seed").value || "").trim();
  const parsedAudioSeed =
    rawAudioSeed === "" || Number.isNaN(Number(rawAudioSeed)) ? -1 : Number(rawAudioSeed);

  const styleText = ($("audio-style")?.value || "").trim();
  const payload = {
    mode,
    prompt,
    negative_prompt: $("audio-negative").value.trim(),
    speed: Number($("audio-speed").value) || 1.0,
    language: "auto",
    pitch: Number($("audio-pitch").value) || 0.0,
    duration_seconds: Number($("audio-duration").value) || (mode === "music" ? 15.0 : 5.0),
    style: styleText,
    style_tags: styleText,
    guidance_scale: Number($("audio-guidance").value) || 3.5,
    seed: parsedAudioSeed,
    output_format: $("audio-format").value || "wav",
    normalize_audio: $("audio-normalize").checked,
    device: $("audio-device").value || "auto",
    offload_to_cpu: $("audio-offload-cpu").checked,
    low_vram: $("audio-low-vram").checked,
  };
  if (sampleRateRaw) payload.sample_rate = Number(sampleRateRaw);
  if (channelsRaw) payload.channels = Number(channelsRaw);
  if (bpmRaw) payload.bpm = Number(bpmRaw);
  if (backendId) payload.backend_id = backendId;
  if (modelId) payload.model_id = modelId;

  state.audioSubmitting = true;
  $("btn-audio-generate").disabled = true;
  try {
    state.audioJobStartedClientAt = Date.now();
    const job = await api.submitAudioJob(payload);
    state.lastTerminalAudioJobId = null;
    state.audioSubmitting = false;
    state.activeAudioJobId = job.id;
    renderAudioProgress(job);

    if (state.activeAudioStreamAbort) state.activeAudioStreamAbort.abort();
    const controller = new AbortController();
    state.activeAudioStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/audio/events?job_id=${encodeURIComponent(job.id)}`,
      (snap) => renderAudioProgress(snap),
      controller.signal
    );
  } catch (err) {
    state.audioSubmitting = false;
    if (err.name !== "AbortError") {
      stopAudioElapsedTicker();
      state.activeAudioJobId = null;
      state.audioJobStartedClientAt = null;
      toast(err.message, "error");
      syncAudioModes();
    }
  }
}

async function loadAudioHistory() {
  const list = $("audio-history-list");
  if (!list) return;
  const modeFilter = $("audio-history-mode-filter")?.value || "";
  const query = $("audio-history-search")?.value?.trim() || "";
  try {
    const jobs = await api.listAudioJobs({ mode: modeFilter, query, limit: 50 });
    state.audioJobs = jobs;
    $("audio-history-count").textContent =
      jobs.length === 0
        ? i18n.t("audio.history_count_zero")
        : jobs.length === 1
          ? i18n.t("audio.history_count_one")
          : i18n.t("audio.history_count_many", { count: jobs.length });

    list.textContent = "";
    if (!jobs.length) {
      list.append(
        el("div", { class: "empty-state" }, [
          el("p", {
            text: query || modeFilter ? i18n.t("audio.history_empty_search") : i18n.t("audio.history_empty"),
          }),
        ])
      );
      return;
    }

    for (const job of jobs) {
      const stateBadgeClass =
        job.state === "completed"
          ? "badge badge-active"
          : job.state === "failed"
            ? "badge badge-error"
            : "badge badge-idle";
      const stateLabel =
        job.state === "failed"
          ? i18n.t("audio.state_failed", { code: job.error_code || "error" })
          : i18n.t(`audio.state_${job.state}`);

      /** @type {HTMLElement[]} */
      const children = [
        el("div", { class: "audio-job-top" }, [
          el("div", { class: "audio-job-prompt", text: job.parameters?.prompt || job.id }),
          el("span", { class: stateBadgeClass, text: stateLabel }),
        ]),
        el("div", { class: "audio-meta-row" }, formatAudioMetaPills(job)),
      ];
      if (job.state === "failed" && job.error_detail) {
        children.push(el("p", { class: "audio-ext-status status-err", text: job.error_detail }));
      }

      if (job.state === "completed" && job.audio_url) {
        const inlineAudio = el("audio", {
          class: "audio-job-player",
          controls: true,
          preload: "none",
        });
        api.resolveMediaSrc(job.audio_url).then((src) => {
          inlineAudio.src = src;
        });
        children.push(inlineAudio);
      }

      const actions = [];
      if (job.state === "completed" && job.audio_url) {
        actions.push(
          el("button", {
            type: "button",
            class: "btn btn-xs btn-ghost",
            text: i18n.t("audio.play"),
            onclick: () => loadAudioInFeaturedPlayer(job),
          })
        );
        const dlLink = el("a", {
          class: "btn btn-xs btn-ghost",
          href: `${job.audio_url}?download=true`,
          download: job.output_filename || `${job.id}.${job.output_format || "wav"}`,
          text: i18n.t("audio.download"),
        });
        if (api.getToken()) {
          api.resolveMediaSrc(job.audio_url).then((src) => {
            dlLink.href = src;
          });
        }
        actions.push(dlLink);
      }
      actions.push(
        el("button", {
          type: "button",
          class: "btn btn-xs btn-ghost",
          text: i18n.t("audio.reuse_params"),
          onclick: () => {
            const p = job.parameters || {};
            setAudioMode(job.mode || p.mode || "tts");
            $("audio-prompt").value = p.prompt || "";
            autoResizeAudioTextarea($("audio-prompt"), { minPx: 112, focusMinPx: 152, maxPx: 360 });
            if ($("audio-style")) {
              $("audio-style").value = p.style || p.style_tags || "";
              autoResizeAudioTextarea($("audio-style"), { minPx: 44, focusMinPx: 92, maxPx: 220 });
            }
            $("audio-negative").value = p.negative_prompt || "";
            $("audio-speed").value = String(p.speed ?? 1.0);
            $("audio-speed-val").textContent = Number(p.speed ?? 1.0).toFixed(2);
            $("audio-pitch").value = String(p.pitch ?? 0.0);
            $("audio-pitch-val").textContent = Number(p.pitch ?? 0.0).toFixed(1);
            $("audio-duration").value = String(p.duration_seconds ?? (job.mode === "music" ? 15.0 : 5.0));
            $("audio-duration-val").textContent = Number(p.duration_seconds ?? (job.mode === "music" ? 15.0 : 5.0)).toFixed(1);
            $("audio-bpm").value = p.bpm != null ? String(p.bpm) : "";
            $("audio-guidance").value = String(p.guidance_scale ?? 3.5);
            $("audio-guidance-val").textContent = Number(p.guidance_scale ?? 3.5).toFixed(1);
            $("audio-format").value = p.output_format || "wav";
            $("audio-seed").value = String(job.resolved_seed ?? p.seed ?? -1);
            $("audio-sample-rate").value = p.sample_rate ? String(p.sample_rate) : "";
            $("audio-channels").value = p.channels ? String(p.channels) : "";
            $("audio-normalize").checked = Boolean(p.normalize_audio ?? true);
            $("audio-offload-cpu").checked = Boolean(p.offload_to_cpu ?? true);
            $("audio-low-vram").checked = Boolean(p.low_vram ?? true);
            updateAudioReadout();
            toast(i18n.t("audio.reused_toast"), "success");
          },
        })
      );
      actions.push(
        el("button", {
          type: "button",
          class: "btn btn-xs btn-ghost btn-danger-text",
          text: i18n.t("audio.delete"),
          onclick: async () => {
            try {
              await api.deleteAudioJob(job.id);
              api.revokeMediaSrc(job.audio_url);
              if (state.selectedAudioJobId === job.id) {
                state.selectedAudioJobId = null;
                if ($("audio-featured-player")) {
                  $("audio-featured-player").pause();
                  $("audio-featured-player").removeAttribute("src");
                }
                if ($("audio-player-deck")) $("audio-player-deck").hidden = true;
              }
              toast(i18n.t("audio.deleted_toast"));
              loadAudioHistory();
            } catch (err) {
              toast(err.message, "error");
            }
          },
        })
      );
      children.push(el("div", { class: "audio-job-actions" }, actions));

      const card = el(
        "div",
        {
          class: `audio-job-card${state.selectedAudioJobId === job.id ? " selected" : ""}`,
        },
        children
      );
      list.append(card);
    }

    if (!state.selectedAudioJobId) {
      const firstCompleted = jobs.find((j) => j.state === "completed" && j.audio_url);
      if (firstCompleted) {
        loadAudioInFeaturedPlayer(firstCompleted);
      }
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

function syncAudioConfigUI(cfg) {
  if (!cfg) return;
  state.audioConfig = cfg;
  const urlVal = cfg.external_url || "";
  const styleVal = cfg.api_style || "auto";
  const allowPriv = Boolean(cfg.allow_private_network);
  const status = cfg.status || null;

  if ($("audio-ext-url") && document.activeElement !== $("audio-ext-url")) {
    $("audio-ext-url").value = urlVal;
  }
  if ($("audio-ext-style")) $("audio-ext-style").value = styleVal;
  if ($("set-audio-ext-url") && document.activeElement !== $("set-audio-ext-url")) {
    $("set-audio-ext-url").value = urlVal;
  }
  if ($("set-audio-ext-style")) $("set-audio-ext-style").value = styleVal;
  if ($("set-audio-ext-allow-private")) $("set-audio-ext-allow-private").checked = allowPriv;

  const sourceLabel =
    cfg.source === "saved"
      ? i18n.t("audio.ext_source_saved")
      : cfg.source === "env"
        ? i18n.t("audio.ext_source_env")
        : "";
  if ($("audio-ext-source-badge")) {
    $("audio-ext-source-badge").textContent = sourceLabel;
    $("audio-ext-source-badge").hidden = !sourceLabel;
  }
  if ($("set-audio-ext-badge")) {
    $("set-audio-ext-badge").textContent = sourceLabel || i18n.t("audio.ext_status_unset");
    $("set-audio-ext-badge").className = status?.available
      ? "badge badge-active"
      : urlVal
        ? "badge badge-error"
        : "badge badge-idle";
  }
  if ($("btn-set-audio-ext-reset")) {
    $("btn-set-audio-ext-reset").hidden = !(cfg.source === "saved" && cfg.env_external_url);
  }

  let statusText = i18n.t("audio.ext_status_unset");
  let statusClass = "audio-ext-status muted-text";
  if (urlVal) {
    if (status?.available) {
      const runtimeBits = [];
      if (status.active_device) runtimeBits.push(status.active_device.toUpperCase());
      if (status.memory_mode) runtimeBits.push(status.memory_mode);
      if (status.process_rss_gb != null) runtimeBits.push(`RAM ${status.process_rss_gb} GB`);
      if (status.vram_free_gb != null) runtimeBits.push(`VRAM ${status.vram_free_gb} GB free`);
      statusText = runtimeBits.length
        ? `${i18n.t("audio.ext_status_ready", { url: urlVal })} · ${runtimeBits.join(" · ")}`
        : i18n.t("audio.ext_status_ready", { url: urlVal });
      statusClass = "audio-ext-status status-ok";
    } else {
      const detail = status?.error_detail || status?.error_code || "unreachable";
      statusText = i18n.t("audio.ext_status_offline", { detail });
      statusClass = "audio-ext-status status-err";
    }
  }
  for (const id of ["audio-ext-status", "set-audio-ext-status"]) {
    const node = $(id);
    if (node) {
      node.textContent = statusText;
      node.className = statusClass;
    }
  }
  syncAudioExtPanelVisibility();
}

function syncAudioExtPanelVisibility() {
  const selected = syncAudioModes();
  const box = $("audio-external-config-box");
  if (!box) return;
  const selVal = $("audio-backend-select")?.value || "";
  const available = (state.audioCapabilities?.backends || []).filter((b) => b.available);
  const extBackend = (state.audioCapabilities?.backends || []).find((b) => b.id === "external-http");
  const isExternalSelected =
    selVal === "external-http" ||
    (selVal === "" && selected?.id === "external-http");
  const shouldShow =
    state.audioExtBoxExpanded || selVal === "external-http" || available.length === 0;
  box.hidden = !shouldShow;

  // Keep local device dropdown honest when targeting an external runner that owns its own device/memory mode
  const devSelect = $("audio-device");
  const devNote = $("audio-device-runner-note");
  if (devSelect && devNote) {
    if (isExternalSelected && extBackend?.active_device) {
      devSelect.disabled = true;
      devNote.hidden = false;
      devNote.textContent = i18n.t("audio.device_managed_by_runner", {
        device: extBackend.active_device.toUpperCase(),
        mode: extBackend.memory_mode || "staged",
      });
    } else {
      devSelect.disabled = false;
      devNote.hidden = true;
    }
  }
}

async function refreshAudioConfig() {
  try {
    const cfg = await api.getAudioConfig();
    syncAudioConfigUI(cfg);
  } catch {
    // Ignore when auth is pending
  }
}

async function saveExternalAudioConfigFrom({ url = "", apiStyle = "auto", allowPrivate = false, resetToEnv = false }) {
  try {
    const body = resetToEnv
      ? { reset_to_env: true }
      : {
          external_url: (url || "").trim() || null,
          api_style: apiStyle || "auto",
          allow_private_network: Boolean(allowPrivate),
        };
    const saved = await api.saveAudioConfig(body);
    syncAudioConfigUI(saved);
    if (saved.status?.available) {
      toast(i18n.t("audio.ext_saved_ready"), "success");
    } else if (saved.external_url) {
      const detail = saved.status?.error_detail;
      toast(
        detail
          ? `${i18n.t("audio.ext_saved_offline")} (${detail})`
          : i18n.t("audio.ext_saved_offline"),
        "error"
      );
    } else {
      toast(i18n.t("settings.local_saved"), "success");
    }
    if (state.view === "audio") {
      await refreshAudioView();
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function refreshAudioView() {
  try {
    const [info, audioCfg] = await Promise.all([
      api.audioCapabilities(),
      api.getAudioConfig().catch(() => null),
    ]);
    state.audioCapabilities = info;

    const available = (info.backends || []).filter((b) => b.available);
    const extBackend = (info.backends || []).find((b) => b.id === "external-http");
    const sub = $("audio-engine-subtitle");
    if (sub) {
      if (available.length) {
        sub.textContent = i18n.t("audio.backend_ready", {
          count: available.length,
          name: info.default_backend || available[0].id,
        });
      } else if (extBackend?.endpoint && extBackend?.error_detail) {
        sub.textContent = i18n.t("audio.ext_status_offline", { detail: extBackend.error_detail });
      } else {
        sub.textContent = i18n.t("audio.backend_missing");
      }
    }

    const ffBadge = $("audio-ffmpeg-badge");
    if (ffBadge) {
      ffBadge.textContent = info.ffmpeg_available
        ? i18n.t("audio.ffmpeg_ok")
        : i18n.t("audio.ffmpeg_fallback");
      ffBadge.className = info.ffmpeg_available ? "badge badge-active" : "badge badge-idle";
    }

    const sel = $("audio-backend-select");
    if (sel) {
      const prev = sel.value;
      sel.textContent = "";
      if (available.length) {
        sel.append(
          el("option", {
            value: "",
            text: i18n.t("audio.backend_auto", { name: info.default_backend || available[0].id }),
          })
        );
      }
      for (const b of info.backends || []) {
        const modeTag =
          b.kind === "external"
            ? i18n.t("audio.backend_external")
            : b.uses_local_gpu
              ? i18n.t("audio.backend_local_gpu")
              : i18n.t("audio.backend_local_cpu");
        const statusTag = b.available ? "ready" : b.error_code || "unavailable";
        sel.append(
          el("option", {
            value: b.id,
            text: `${b.id} (${modeTag} · ${statusTag})`,
          })
        );
      }
      if (!info.backends?.length) {
        sel.append(el("option", { value: "", text: i18n.t("audio.backend_none") }));
      } else if (prev && info.backends.some((b) => b.id === prev)) {
        sel.value = prev;
      } else if (!available.length && extBackend) {
        sel.value = "external-http";
      }
    }

    if (audioCfg) {
      syncAudioConfigUI(audioCfg);
    } else {
      syncAudioExtPanelVisibility();
    }

    setAudioMode(state.audioMode || "tts");
    await Promise.all([loadAudioHistory(), refreshVramStatus()]);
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
        modeSelect.hidden = m.backend === "ollama";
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
        const loadedViaMeta = Boolean(m.metadata?.loaded);
        const loadedViaStrata =
          m.backend === "strata" &&
          Boolean(state.strataStatus?.running) &&
          (state.strataStatus?.model_id === m.id || state.strataStatus?.model_name === m.location);
        const loadedName = state.vram?.text_loaded_model;
        const loadedViaVram =
          loadedName &&
          (loadedName === m.name ||
            (m.location && m.location.endsWith(`/${loadedName}`)) ||
            loadedName === m.location);
        const isLoaded = loadedViaMeta || loadedViaStrata || loadedViaVram;

        const titleChildren = [el("span", { class: "list-row-title", text: m.name })];
        if (isLoaded) {
          titleChildren.push(
            el("span", { class: "badge badge-loaded" }, [
              el("span", { class: "dot dot-image" }),
              document.createTextNode(i18n.t("models.loaded_badge")),
            ])
          );
        }
        llmList.append(
          el("div", { class: isLoaded ? "list-row list-row-loaded" : "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("div", { class: "list-row-title-wrap" }, titleChildren),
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
                    await api.loadTextModel(m.id, offloadSettings(
                      m, modeSelect.value, modeSelect.value === "cpu" ? 0 : 99
                    ));
                    toast(`${m.name}`, "success");
                    await Promise.all([refreshVramStatus(), refreshStrataStatus()]);
                    await refreshModelsView();
                  } catch (err) {
                    toast(err.message, "error");
                  }
                },
              }),
              el("button", {
                type: "button",
                class: isLoaded ? "btn btn-sm btn-ghost btn-unload-active" : "btn btn-sm btn-ghost",
                text: i18n.t("models.unload"),
                onclick: async (ev) => {
                  const btn = ev.currentTarget;
                  if (btn) btn.disabled = true;
                  try {
                    await api.unloadTextModel(m.id);
                    await Promise.all([refreshVramStatus(), refreshStrataStatus()]);
                    await refreshModelsView();
                    toast(i18n.t("models.unloaded_toast", { name: m.name }), "success");
                  } catch (err) {
                    toast(err.message, "error");
                  } finally {
                    if (btn) btn.disabled = false;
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
    if (settings.access_mode && ["locked", "restricted", "full_access"].includes(settings.access_mode)) {
      state.agentAccessMode = settings.access_mode;
      try {
        localStorage.setItem(AGENT_ACCESS_MODE_KEY, settings.access_mode);
      } catch {
        // Ignore storage errors
      }
    }
    if ($("agent-access-mode")) $("agent-access-mode").value = state.agentAccessMode;
    for (const btn of document.querySelectorAll("#agent-access-bar [data-access-mode]")) {
      const active = btn.dataset.accessMode === state.agentAccessMode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    $("agent-max-steps").value = settings.max_steps ?? "";
    $("agent-protocol").value = settings.protocol;
    const effectiveWebAccess = Boolean(state.internetEnabled || settings.web_access);
    $("agent-web-access").checked = effectiveWebAccess;
    if ($("btn-internet-toggle")) {
      $("btn-internet-toggle").setAttribute("aria-pressed", String(effectiveWebAccess));
    }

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
            vram.video_loaded_model ? `Video: ${vram.video_loaded_model}` : null,
            vram.audio_loaded_model ? `Audio: ${vram.audio_loaded_model}` : null,
            vram.waiting_workloads?.length ? i18n.t("chat.gpu_queue") + " " + vram.waiting_workloads.join(" → ") : null,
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
    const [diag, vram, textEngines, imgEngine, videoInfo, audioCaps] = await Promise.all([
      api.textDiagnostics(),
      api.vramStatus(),
      api.textEngines(),
      api.imageEngines(),
      api.videoBackends().catch(() => null),
      api.audioCapabilities().catch(() => null),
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
    for (const vb of videoInfo?.backends || []) {
      engList.append(
        el("div", { class: "list-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", {
              class: "list-row-title",
              text: `video:${vb.id} (${vb.available ? "Available" : "Unavailable"})`,
            }),
            el("span", {
              class: "list-row-sub",
              text: [
                vb.kind,
                vb.version || null,
                vb.endpoint || vb.executable || null,
                vb.error_detail || vb.error_code || null,
              ]
                .filter(Boolean)
                .join(" · "),
            }),
          ]),
        ])
      );
    }
    for (const ab of audioCaps?.backends || []) {
      engList.append(
        el("div", { class: "list-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", {
              class: "list-row-title",
              text: `audio:${ab.id} (${ab.available ? "Available" : "Unavailable"})`,
            }),
            el("span", {
              class: "list-row-sub",
              text: [
                ab.kind,
                ab.active_device ? `Device: ${ab.active_device}` : null,
                ab.memory_mode ? `Mode: ${ab.memory_mode}` : null,
                ab.gpu_name || null,
                ab.process_rss_gb != null ? `RSS: ${ab.process_rss_gb} GB` : null,
                ab.endpoint || ab.executable || null,
                !ab.available ? ab.error_detail || ab.error_code || null : null,
              ]
                .filter(Boolean)
                .join(" · "),
            }),
          ]),
        ])
      );
    }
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
      if (dot) dot.className = `dot ${status === "connected" ? "dot-image" : status === "connecting" ? "dot-switching" : "dot-error"}`;
    },
    onMessage(ev) {
      if (ev.type === "settings.updated" && ev.settings) {
        applySettingsState(ev.settings);
      } else if (ev.type === "vram.updated" && ev.task) {
        renderVramPill(ev.task);
      } else if (ev.type === "generation.updated" && ev.task) {
        if (state.activeTextJobId && ev.task.id === state.activeTextJobId && state.streamNode) {
          scheduleStreamUpdate(ev.task);
        }
      } else if (ev.type === "agent.updated" && ev.task) {
        if (state.activeAgentRunId && ev.task.id === state.activeAgentRunId && state.onActiveAgentSnapshot) {
          state.onActiveAgentSnapshot(ev.task);
        }
      } else if (ev.type === "image.updated" && ev.task) {
        if (state.activeImageJobId === ev.task.id) {
          renderImageProgress(ev.task);
        }
      } else if (ev.type === "video.updated" && ev.task) {
        if (state.activeVideoJobId === ev.task.id) {
          renderVideoProgress(ev.task);
        }
      } else if (ev.type === "audio.updated" && ev.task) {
        if (state.activeAudioJobId === ev.task.id) {
          renderAudioProgress(ev.task);
        } else if (state.view === "audio" && ["completed", "failed", "cancelled"].includes(ev.task.state)) {
          loadAudioHistory();
        }
      } else if (ev.type === "artifact_updated" && ev.task) {
        if (ev.task.conversation_id === state.activeConvId) {
          refreshConversationArtifacts(state.activeConvId);
        }
      } else if (ev.type === "context_compacted" && ev.task) {
        if (!ev.task.conversation_id || ev.task.conversation_id === state.activeConvId) {
          const afterTok = Number(ev.task.after_tokens);
          const ctxLim = Number(ev.task.context_limit);
          if (Number.isFinite(afterTok) && afterTok >= 0) {
            state.lastTurnPromptTokens = afterTok;
            state.lastTurnGenTokens = 0;
            if (state.activeAgentRunId) {
              state.activeAgentContext = { promptTokens: afterTok, generatedTokens: 0 };
            }
            updateContextRing({
              promptTokens: afterTok,
              generatedTokens: 0,
              estimated: true,
              contextLimit: Number.isFinite(ctxLim) && ctxLim >= 512 ? ctxLim : null,
            });
          }
          const beforePct = Number(ev.task.before_pct);
          const afterPct = Number(ev.task.after_pct);
          if (Number.isFinite(beforePct) && Number.isFinite(afterPct)) {
            toast(
              i18n.t("chat.context_compacted", {
                before: Math.round(beforePct),
                after: Math.round(afterPct),
              }),
              "info"
            );
          }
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
  renderShortcutsLists();
  syncMinimalModeButton();
  if (state.audioConfig) syncAudioConfigUI(state.audioConfig);
  if (!$("chat-model-drawer").hidden) renderDrawerModelList();
  updateResolutionReadout();
  if (state.view === "images") refreshImagesView();
  if (state.view === "videos") refreshVideosView();
  if (state.view === "audio") refreshAudioView();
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
  $("btn-minimal-mode")?.addEventListener("click", () => applyMinimalMode(!state.minimalMode));
  $("btn-open-drawer").addEventListener("click", openDrawer);
  $("btn-close-drawer").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);
  $("vram-pill").addEventListener("click", () => setView("hardware"));

  const doUnloadAll = async (ev) => {
    const triggerBtn = ev?.currentTarget;
    if (triggerBtn) triggerBtn.disabled = true;
    toast(i18n.t("vram.releasing"));
    try {
      const vram = await api.unloadVram();
      renderVramPill(vram);
      await refreshStrataStatus();
      if (state.view === "models") {
        await refreshModelsView();
      }
      toast(i18n.t("vram.released"), "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  };
  $("btn-quick-unload").addEventListener("click", doUnloadAll);
  $("btn-vram-unload-all").addEventListener("click", doUnloadAll);
  $("btn-overflow-unload")?.addEventListener("click", (ev) => {
    const menu = $("chat-overflow-menu");
    if (menu) menu.hidden = true;
    $("btn-chat-overflow")?.setAttribute("aria-expanded", "false");
    doUnloadAll(ev);
  });

  // Chat Model, Custom Instructions & Runtime Drawer
  $("btn-model-drawer").addEventListener("click", toggleModelDrawer);
  document.addEventListener("click", (e) => {
    const headerWrap = document.querySelector(".chat-header-wrap");
    const topbarControls = $("topbar-chat-controls");
    if (
      headerWrap &&
      !headerWrap.contains(e.target) &&
      (!topbarControls || !topbarControls.contains(e.target)) &&
      !$("chat-model-drawer").hidden
    ) {
      closeChatDrawers();
    }
  });
  $("drawer-model-search").addEventListener("input", renderDrawerModelList);
  $("btn-drawer-scan-models").addEventListener("click", async () => {
    const btn = $("btn-drawer-scan-models");
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Skanowanie…";
    try {
      await api.scanTextModels();
      await refreshModelsView();
      renderDrawerModelList();
      toast("Zeskanowano modele lokalne", "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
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
  $("rt-ctx").addEventListener("input", () => updateRuntimeVramEstimate(true, { fromSlider: true }));
  const commitCustomCtxInput = () => {
    const activeModel = state.textModels.find((m) => m.id === $("chat-model-select").value) || null;
    const maxCtx = getModelMaxContext(activeModel);
    const parsed = Number($("rt-ctx-val").value);
    const clamped =
      Number.isFinite(parsed) && parsed > 0
        ? Math.max(CTX_MIN_TOKENS, Math.min(maxCtx, Math.round(parsed)))
        : defaultSafeContextForModel(activeModel);
    updateRuntimeVramEstimate(true, { ctxOverride: clamped });
  };
  $("rt-ctx-val").addEventListener("input", () => {
    const parsed = Number($("rt-ctx-val").value);
    if (Number.isFinite(parsed) && parsed >= CTX_MIN_TOKENS) {
      updateRuntimeVramEstimate(false, { ctxOverride: parsed, preserveInput: true });
    }
  });
  $("rt-ctx-val").addEventListener("change", commitCustomCtxInput);
  $("rt-ctx-val").addEventListener("blur", commitCustomCtxInput);
  $("rt-ctx-val").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commitCustomCtxInput();
      $("rt-ctx-val").blur();
    }
  });
  for (const btn of document.querySelectorAll("#rt-ctx-presets [data-ctx-preset]")) {
    btn.addEventListener("click", () => {
      const activeModel = state.textModels.find((m) => m.id === $("chat-model-select").value) || null;
      const maxCtx = getModelMaxContext(activeModel);
      const targetCtx = btn.dataset.ctxPreset === "max" ? maxCtx : Number(btn.dataset.ctxPreset);
      updateRuntimeVramEstimate(true, { ctxOverride: targetCtx });
    });
  }
  $("rt-kv-k").addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-kv-v").addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("btn-shortcuts-help").addEventListener("click", openShortcutsModal);
  for (const id of ["rt-top-p", "rt-min-p"]) {
    $(id)?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  }
  $("rt-temp").addEventListener("input", () => updateRuntimeVramEstimate(true));
  for (const btn of document.querySelectorAll("#rt-temp-presets [data-temp-preset]")) {
    btn.addEventListener("click", () => {
      $("rt-temp").value = btn.dataset.tempPreset;
      updateRuntimeVramEstimate(true);
    });
  }
  $("rt-repeat-penalty")?.addEventListener("input", () => updateRuntimeVramEstimate(true));
  $("rt-threads")?.addEventListener("input", () => updateRuntimeVramEstimate(true));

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
    const effectiveThreads =
      rt.threads != null && Number(rt.threads) >= 1 ? Math.min(32, Math.round(Number(rt.threads))) : null;
    const specFields = resolveSpecRequestFields(rt.spec_mode || "auto", activeModel);
    const effectiveEnableMmproj = hasCompanionMmproj(activeModel)
      ? Boolean(rt.enable_mmproj)
      : null;

    const loadParams = {
      ...offloadSettings(activeModel, rt.gpu_offload_mode, effectiveLayers),
      threads: effectiveThreads,
      context_size: Number(rt.context_size) || 4096,
      cache_type_k: rt.cache_type_k || "f16",
      cache_type_v: rt.cache_type_v || "f16",
      ...(rt.kv_offload === false ? { kv_offload: false } : {}),
      ...(rt.rope_scaling ? { rope_scaling: rt.rope_scaling } : {}),
      flash_attention: rt.flash_attention !== false,
      ...(effectiveEnableMmproj !== null ? { enable_mmproj: effectiveEnableMmproj } : {}),
      ...specFields,
      temperature: Number(rt.temperature),
      top_p: Number(rt.top_p ?? 0.9),
      min_p: rt.min_p != null ? Number(rt.min_p) : null,
      repeat_penalty: Number(rt.repeat_penalty ?? 1.05),
      max_tokens: null,
      system_prompt: getEffectiveSystemPrompt().trim(),
    };
    const btn = $("btn-runtime-apply");
    const origBtnText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Ładowanie…";
    const isStrataTarget =
      activeModel?.backend === "strata" ||
      (Boolean(state.strataStatus?.running) && state.strataStatus?.model_id === modelId);
    try {
      if (isStrataTarget) {
        const targetCtx = Math.max(CTX_MIN_TOKENS, Math.round(Number(rt.context_size) || 16384));
        const profilePath =
          activeModel?.metadata?.strata_profile || state.strataStatus?.profile_path || null;
        const startPayload = { max_context: targetCtx };
        if (profilePath) startPayload.profile_path = profilePath;
        const st = await api.strataStart(startPayload);
        state.strataStatus = st;
        updateStrataPillUI(st);
        const appliedCtx = Number(st.context_length ?? st.context_size) || targetCtx;
        loadParams.context_size = appliedCtx;
        state.chatRuntime.context_size = appliedCtx;
        const models = await api.listTextModels().catch(() => null);
        if (Array.isArray(models)) {
          state.textModels = models;
          populateChatModelSelect();
          if ($("chat-model-select")) $("chat-model-select").value = st.model_id || modelId;
        } else if (activeModel) {
          activeModel.metadata = {
            ...(activeModel.metadata || {}),
            context_length: appliedCtx,
            max_context_length: Math.max(Number(st.max_context_length || 262144), appliedCtx),
          };
        }
        saveRuntimeForModel(st.model_id || modelId, state.chatRuntime);
        if (state.activeConvId) {
          try {
            const updated = await api.updateConversation(state.activeConvId, {
              model_id: st.model_id || modelId,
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
        updateRuntimeVramEstimate(false, { ctxOverride: appliedCtx });
        updateModelPill();
        updateContextRing();
        refreshVramStatus();
        refreshEngineDiagnostics();
        closeChatDrawers();
        if (st.context_clamped || appliedCtx < targetCtx) {
          toast(
            i18n.t("chat.strata_context_clamped").replace("{ctx}", String(appliedCtx)),
            "warning"
          );
        } else {
          toast(
            i18n.t("chat.strata_context_applied").replace("{ctx}", String(appliedCtx)),
            "success"
          );
        }
      } else {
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
        updateContextRing();
        refreshVramStatus();
        refreshEngineDiagnostics();
        refreshStrataStatus();
        closeChatDrawers();
        toast(i18n.t("chat.runtime_applied"), "success");
      }
    } catch (err) {
      refreshEngineDiagnostics();
      if (isStrataTarget) {
        await refreshStrataStatus();
        const isVramErr =
          err?.status === 503 ||
          err?.code === "out_of_memory" ||
          /vram|out of memory|insufficient|oom/i.test(String(err?.message || ""));
        if (isVramErr) {
          toast(
            err?.message ||
              i18n
                .t("chat.strata_vram_oom")
                .replace("{ctx}", String(Number(rt.context_size) || 16384)),
            "error"
          );
        } else {
          toast(err?.message || "Failed to reload Strata", "error");
        }
      } else {
        toast(err.message, "error");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = origBtnText;
    }
  });

  $("instructions-scope").addEventListener("change", syncInstructionsUI);
  $("btn-instructions-clear").addEventListener("click", () => {
    $("chat-system-prompt").value = "";
    updateInstructionsTokenBadge();
    updateContextRing();
    persistInstructionsNow(true);
  });
  for (const btn of document.querySelectorAll("#instructions-presets [data-sys-preset]")) {
    btn.addEventListener("click", () => {
      const key = btn.dataset.sysPreset;
      if (key in SYSTEM_PROMPT_PRESETS) {
        $("chat-system-prompt").value = SYSTEM_PROMPT_PRESETS[key];
        updateInstructionsTokenBadge();
        updateContextRing();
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
    updateInstructionsTokenBadge();
    updateContextRing();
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
  let preparingTurn = false;
  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (preparingTurn || state.textGenerationInFlight || state.activeAgentRunId) return;
    preparingTurn = true;
    try {
      await handleChatSubmit(event);
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), "error");
    } finally {
      preparingTurn = false;
    }
  });
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      $("chat-form").requestSubmit();
    }
  });
  $("chat-input").addEventListener("input", (e) => {
    clearContextPreview();
    const field = $("chat-input");
    field.style.height = "auto";
    const maxPx = Math.max(160, Math.round(window.innerHeight * 0.48));
    field.style.height = Math.min(maxPx, field.scrollHeight) + "px";
    updateContextRing();
  });

  // File attachments: button click, file picker, clipboard paste (Ctrl+V), and drag & drop
  $("btn-attach-file")?.addEventListener("click", () => {
    $("chat-file-input")?.click();
  });
  $("chat-file-input")?.addEventListener("change", (e) => {
    const field = $("chat-file-input");
    if (field.files?.length) {
      processAttachedFiles(field.files);
      field.value = "";
    }
  });
  $("chat-input")?.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items ? Array.from(e.clipboardData.items) : [];
    const pastedFiles = items
      .filter((item) => item.kind === "file")
      .map((item) => item.getAsFile())
      .filter(Boolean);
    if (pastedFiles.length) {
      e.preventDefault();
      processAttachedFiles(pastedFiles);
    }
  });
  const composerShell = $("chat-form")?.querySelector(".chat-composer-shell");
  if (composerShell) {
    let dragDepth = 0;
    composerShell.addEventListener("dragenter", (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      dragDepth += 1;
      composerShell.classList.add("drag-over");
    });
    composerShell.addEventListener("dragover", (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    });
    composerShell.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) composerShell.classList.remove("drag-over");
    });
    composerShell.addEventListener("drop", (e) => {
      e.preventDefault();
      dragDepth = 0;
      composerShell.classList.remove("drag-over");
      if (e.dataTransfer?.files?.length) {
        processAttachedFiles(e.dataTransfer.files);
      }
    });
  }
  $("rt-kv-ram-offload")?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-rope-scaling")?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-flash-attn")?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-enable-mmproj")?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("rt-spec-type")?.addEventListener("change", () => updateRuntimeVramEstimate(true));
  $("btn-topbar-vision")?.addEventListener("click", async () => {
    const modelId = $("chat-model-select")?.value || "";
    const activeModel = state.textModels.find((m) => m.id === modelId) || null;
    if (!activeModel || !hasCompanionMmproj(activeModel)) return;
    const nextEnabled = !Boolean(state.chatRuntime.enable_mmproj);
    state.chatRuntime.enable_mmproj = nextEnabled;
    if ($("rt-enable-mmproj")) $("rt-enable-mmproj").checked = nextEnabled;
    updateRuntimeVramEstimate(true);
    const btn = $("btn-topbar-vision");
    if (btn) btn.disabled = true;
    toast(
      nextEnabled ? i18n.t("chat.vision_reloading_on") : i18n.t("chat.vision_reloading_off"),
      "info"
    );
    try {
      const rt = state.chatRuntime;
      const maxLayers = getModelMaxLayers(activeModel);
      const effectiveLayers =
        rt.gpu_offload_mode === "cpu"
          ? 0
          : rt.gpu_layers >= maxLayers
            ? 99
            : Number(rt.gpu_layers);
      const effectiveThreads =
        rt.threads != null && Number(rt.threads) >= 1
          ? Math.min(32, Math.round(Number(rt.threads)))
          : null;
      const specFields = resolveSpecRequestFields(rt.spec_mode || "auto", activeModel);
      await api.loadTextModel(modelId, {
        ...offloadSettings(activeModel, rt.gpu_offload_mode, effectiveLayers),
        threads: effectiveThreads,
        context_size: Number(rt.context_size) || 16384,
        cache_type_k: rt.cache_type_k || "q8_0",
        cache_type_v: rt.cache_type_v || "q8_0",
        ...(rt.kv_offload === false ? { kv_offload: false } : {}),
        ...(rt.rope_scaling ? { rope_scaling: rt.rope_scaling } : {}),
        flash_attention: rt.flash_attention !== false,
        enable_mmproj: nextEnabled,
        ...specFields,
        temperature: Number(rt.temperature),
        top_p: Number(rt.top_p ?? 0.9),
        min_p: rt.min_p != null ? Number(rt.min_p) : null,
        repeat_penalty: Number(rt.repeat_penalty ?? 1.05),
        max_tokens: null,
        system_prompt: getEffectiveSystemPrompt().trim(),
      });
      refreshEngineDiagnostics();
      refreshStrataStatus();
      toast(i18n.t("chat.runtime_applied"), "success");
    } catch (err) {
      toast(err?.message || "Failed to reload model", "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("btn-artifacts-drawer")?.addEventListener("click", () => {
    const drawer = $("artifacts-drawer");
    if (drawer && !drawer.hidden) {
      closeArtifactDrawer();
    } else {
      openArtifactDrawer();
    }
  });
  $("btn-close-artifacts")?.addEventListener("click", closeArtifactDrawer);
  $("artifacts-drawer")?.addEventListener("click", (e) => {
    if (e.target === $("artifacts-drawer")) closeArtifactDrawer();
  });
  $("artifact-version-select")?.addEventListener("change", (e) => {
    const ver = Number(e.target.value);
    if (state.activeArtifactDetail && Number.isFinite(ver)) {
      renderArtifactDetailView(state.activeArtifactDetail, ver);
    }
  });
  $("btn-artifact-insert-ref")?.addEventListener("click", () => {
    if (!state.activeArtifactDetail) return;
    insertArtifactReference(state.activeArtifactDetail.filename);
    closeArtifactDrawer();
  });
  $("btn-artifact-copy")?.addEventListener("click", async () => {
    const det = state.activeArtifactDetail;
    if (!det) return;
    const ver = (det.versions || []).find((v) => v.version === state.activeArtifactVersion);
    const text = ver ? ver.content : det.content;
    const ok = await copyTextToClipboard(text || "");
    toast(ok ? i18n.t("artifacts.copied") : i18n.t("chat.copy_failed"), ok ? "success" : "error");
  });
  $("btn-artifact-download")?.addEventListener("click", () => {
    const det = state.activeArtifactDetail;
    if (!det) return;
    const ver = (det.versions || []).find((v) => v.version === state.activeArtifactVersion);
    downloadArtifactFile(det.filename, ver ? ver.content : det.content);
  });
  $("btn-artifact-delete")?.addEventListener("click", async () => {
    const det = state.activeArtifactDetail;
    if (!det || !state.activeConvId) return;
    try {
      await api.deleteArtifact(state.activeConvId, det.id);
      state.activeArtifactId = null;
      state.activeArtifactDetail = null;
      toast(i18n.t("artifacts.deleted"), "success");
      await refreshConversationArtifacts(state.activeConvId);
    } catch (err) {
      toast(err?.message || "Delete failed", "error");
    }
  });

  $("btn-topbar-strata")?.addEventListener("click", async () => {
    const btn = $("btn-topbar-strata");
    if (!btn) return;
    const isActive = Boolean(state.strataStatus?.running || state.strataStatus?.available);
    btn.disabled = true;
    try {
      if (!isActive) {
        toast(i18n.t("chat.strata_starting"), "info");
        const st = await api.strataStart();
        state.strataStatus = st;
        updateStrataPillUI(st);
        const models = await api.listTextModels();
        state.textModels = Array.isArray(models) ? models : [];
        populateChatModelSelect();
        const targetId =
          st.model_id || state.textModels.find((m) => m.backend === "strata")?.id || "";
        if (targetId && $("chat-model-select")) {
          $("chat-model-select").value = targetId;
          if (state.activeConvId) {
            await api.updateConversation(state.activeConvId, { model_id: targetId }).catch(() => {});
          }
          syncRuntimeControlsFromActive();
          updateModelPill();
        }
        api.vramStatus().then(renderVramPill).catch(() => {});
        refreshEngineDiagnostics();
        toast(
          i18n.t("chat.strata_started").replace("{model}", st.model_name || "Strata"),
          "success"
        );
      } else {
        toast(i18n.t("chat.strata_stopping"), "info");
        const st = await api.strataStop();
        state.strataStatus = st;
        updateStrataPillUI(st);
        const fallback = state.textModels.find((m) => m.backend === "llama.cpp");
        if (fallback && $("chat-model-select")) {
          $("chat-model-select").value = fallback.id;
          if (state.activeConvId) {
            await api.updateConversation(state.activeConvId, { model_id: fallback.id }).catch(() => {});
          }
          syncRuntimeControlsFromActive();
          updateModelPill();
        }
        api.vramStatus().then(renderVramPill).catch(() => {});
        refreshEngineDiagnostics();
        toast(i18n.t("chat.strata_stopped"), "success");
      }
    } catch (err) {
      toast(err?.message || "Strata switch failed", "error");
      refreshStrataStatus();
    } finally {
      btn.disabled = false;
    }
  });

  // Thinking toggle persisted in localStorage
  const syncThinkingBtn = () => {
    const btn = $("btn-thinking-toggle");
    if (btn) btn.setAttribute("aria-pressed", String(Boolean(state.thinkingEnabled)));
  };
  syncThinkingBtn();
  $("btn-thinking-toggle")?.addEventListener("click", () => {
    state.thinkingEnabled = !state.thinkingEnabled;
    try {
      localStorage.setItem(THINKING_STORAGE_KEY, state.thinkingEnabled ? "1" : "0");
    } catch {
      // Ignore storage failures
    }
    syncThinkingBtn();
    toast(i18n.t(state.thinkingEnabled ? "chat.thinking_on" : "chat.thinking_off"));
  });

  // Opt-in Internet toggle persisted in localStorage & synced with Agent web_access
  const syncInternetUI = (enabled) => {
    state.internetEnabled = Boolean(enabled);
    try {
      localStorage.setItem(INTERNET_STORAGE_KEY, state.internetEnabled ? "1" : "0");
    } catch {
      // Ignore storage failures
    }
    const btn = $("btn-internet-toggle");
    if (btn) btn.setAttribute("aria-pressed", String(state.internetEnabled));
    if ($("agent-web-access")) $("agent-web-access").checked = state.internetEnabled;
  };
  syncInternetUI(state.internetEnabled);
  $("btn-internet-toggle")?.addEventListener("click", () => {
    syncInternetUI(!state.internetEnabled);
    toast(state.internetEnabled ? i18n.t("chat.internet_on") : i18n.t("chat.internet_off"));
    if (state.activeConvId && !state.activeAgentRunId && !state.textGenerationInFlight) {
      api
        .saveAgentSettings(state.activeConvId, {
          mode: $("chat-mode-select")?.value === "agent" ? "agent" : $("agent-mode")?.value || "chat",
          access_mode: state.agentAccessMode || "restricted",
          max_steps: Number($("agent-max-steps")?.value) || null,
          protocol: $("agent-protocol")?.value || "auto",
          web_access: state.internetEnabled,
        })
        .catch(() => {});
    }
  });
  $("agent-web-access")?.addEventListener("change", (e) => {
    syncInternetUI(Boolean(e.target.checked));
  });

  // Topbar notifications toggle + Settings sound test button
  syncNotifyToggleBtn();
  $("btn-notify-toggle")?.addEventListener("click", async () => {
    const nextEnabled = !state.localPrefs.notifyComplete;
    state.localPrefs.notifyComplete = nextEnabled;
    saveJsonStorage(LOCAL_PREFS_KEY, state.localPrefs);
    applyLocalPrefsToUI();
    if (nextEnabled) {
      await requestNotificationPermission();
      playNotificationChime("complete", { force: true });
      toast(i18n.t("notifications.enabled_toast"), "success");
    } else {
      toast(i18n.t("notifications.disabled_toast"));
    }
  });
  $("btn-test-sound")?.addEventListener("click", async () => {
    await requestNotificationPermission();
    playNotificationChime("complete", { force: true });
    toast(i18n.t("notifications.test_toast"), "success");
  });

  // Context usage ring hover & click popover
  const ctxAnchor = $("ctx-ring-btn")?.closest(".ctx-ring-anchor");
  const setCtxPop = (open) => {
    const pop = $("ctx-ring-popover");
    if (!pop) return;
    pop.hidden = !open;
    $("ctx-ring-btn")?.setAttribute("aria-expanded", String(open));
    if (open) {
      previewButton.hidden = !state.activeConvId || $("chat-mode-select").value === "agent";
      updateContextRing();
    } else clearContextPreview();
  };
  const previewButton = $("ctx-preview");
  const previewOutput = $("ctx-preview-output");
  const previewExport = $("ctx-preview-export");
  let previewEpoch = 0;
  function clearContextPreview() {
    previewEpoch++;
    previewOutput.textContent = "";
    previewExport.hidden = true;
    previewExport.onclick = null;
  }
  previewButton.addEventListener("click", async () => {
    clearContextPreview();
    const epoch = previewEpoch;
    const id = state.activeConvId;
    if (!id) return;
    previewButton.disabled = true;
    try {
      const result = await api.request("/api/v1/text/conversations/" + encodeURIComponent(id) + "/context-preview", {
        method: "POST",
        body: {
          content: $("chat-input").value, system_prompt: getEffectiveSystemPrompt().trim(),
          context_size: Number(state.chatRuntime.context_size) || 4096,
        },
      });
      if (epoch !== previewEpoch || id !== state.activeConvId) return;
      previewOutput.textContent = [
        i18n.t("chat.preview_result", {
          used: result.estimated_tokens, limit: result.context_size, system: result.system_tokens,
          draft: result.draft_tokens, messages: result.included_messages.length,
          artifacts: Object.keys(result.artifact_versions).length,
        }),
        result.compacted || result.summary_through ? i18n.t("chat.preview_compacted") : "",
        result.estimated_tokens >= result.context_size ? i18n.t("chat.preview_long") : "",
      ].filter(Boolean).join(" ");
      previewExport.hidden = false;
      previewExport.onclick = () => {
        if (state.activeConvId !== id) return;
        const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type: "application/json"}));
        el("a", { href: url, download: "context.json" }).click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      };
    } catch (err) {
      if (epoch === previewEpoch) toast(err.message, "error");
    } finally {
      previewButton.disabled = false;
    }
  });
  $("ctx-ring-btn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const pop = $("ctx-ring-popover");
    setCtxPop(Boolean(pop && (pop.hidden || e.detail > 0 && window.matchMedia("(hover: hover)").matches)));
  });
  // Click and keyboard users must be able to reach the buttons across the popover gap.
  let closePreviewTimer = 0;
  ctxAnchor?.addEventListener("mouseenter", () => {
    clearTimeout(closePreviewTimer);
    setCtxPop(true);
  });
  ctxAnchor?.addEventListener("mouseleave", () => {
    closePreviewTimer = setTimeout(() => {
      if (!ctxAnchor?.contains(document.activeElement)) setCtxPop(false);
    }, 350);
  });
  ctxAnchor?.addEventListener("keydown", (event) => {
    if (event instanceof KeyboardEvent && event.key === "Escape") {
      setCtxPop(false);
      $("ctx-ring-btn").focus();
    }
  });

  // Smart auto-scroll pause + floating scroll-to-bottom button
  $("chat-messages")?.addEventListener("scroll", () => {
    const box = $("chat-messages");
    const distFromBottom = box.scrollHeight - box.scrollTop - box.clientHeight;
    if (distFromBottom > 60) {
      state.autoScrollPinned = false;
      if ($("btn-scroll-bottom")) $("btn-scroll-bottom").hidden = false;
    } else if (distFromBottom < 40) {
      state.autoScrollPinned = true;
      if ($("btn-scroll-bottom")) $("btn-scroll-bottom").hidden = true;
    }
  });
  $("btn-scroll-bottom")?.addEventListener("click", () => {
    const box = $("chat-messages");
    state.autoScrollPinned = true;
    if ($("btn-scroll-bottom")) $("btn-scroll-bottom").hidden = true;
    box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
  });

  // Delegated handlers for code block Copy, Save-to-Artifacts & HTML/SVG Preview buttons
  $("chat-messages")?.addEventListener("click", (e) => {
    const origin = e.target instanceof Element ? e.target : e.target?.parentElement;
    const actionBtn = origin?.closest("[data-code-action]");
    if (!actionBtn) return;
    e.preventDefault();
    e.stopPropagation();
    const block = actionBtn.closest(".md-code-block");
    const codeEl = block?.querySelector("pre > code");
    if (!block || !codeEl) return;
    const code = codeEl.textContent || "";
    const action = actionBtn.dataset.codeAction;
    if (action === "copy") {
      copyTextToClipboard(code).then((ok) => {
        const labelEl = actionBtn.querySelector(".md-code-btn-label");
        if (ok && labelEl) {
          labelEl.textContent = "Copied";
          setTimeout(() => {
            labelEl.textContent = "Copy";
          }, 1200);
        }
        toast(ok ? i18n.t("chat.copied_code") : i18n.t("chat.copy_failed"), ok ? "success" : "error");
      });
      return;
    }
    if (action === "save-artifact") {
      if (!state.activeConvId) {
        toast(i18n.t("artifacts.no_active_conv"), "error");
        return;
      }
      const langRaw = (block.dataset.lang || "").toLowerCase();
      const extMap = {
        python: ".py",
        py: ".py",
        javascript: ".js",
        js: ".js",
        typescript: ".ts",
        ts: ".ts",
        html: ".html",
        css: ".css",
        rust: ".rs",
        rs: ".rs",
        json: ".json",
        yaml: ".yaml",
        yml: ".yaml",
        bash: ".sh",
        sh: ".sh",
        sql: ".sql",
        markdown: ".md",
        md: ".md",
        svg: ".svg",
        xml: ".xml",
        go: ".go",
        c: ".c",
        cpp: ".cpp",
      };
      const ext = extMap[langRaw] || ".txt";
      const count = (state.activeArtifacts?.length || 0) + 1;
      const defaultName =
        langRaw === "html"
          ? `page_${count}.html`
          : langRaw === "markdown" || langRaw === "md"
            ? `plan_${count}.md`
            : `snippet_${count}${ext}`;
      actionBtn.disabled = true;
      api
        .createArtifact(state.activeConvId, {
          filename: defaultName,
          content: code,
          language: langRaw || null,
        })
        .then(async (detail) => {
          toast(i18n.t("artifacts.saved_to_panel", { filename: detail.filename }), "success");
          await openArtifactDrawer(detail.id, detail.version);
        })
        .catch((err) => {
          toast(err?.message || "Failed to save artifact", "error");
        })
        .finally(() => {
          actionBtn.disabled = false;
        });
      return;
    }
    if (action === "preview") {
      const existing = block.querySelector(":scope > .code-preview-wrap");
      const labelEl = actionBtn.querySelector(".md-code-btn-label");
      if (existing) {
        existing.remove();
        actionBtn.classList.remove("active");
        actionBtn.setAttribute("aria-pressed", "false");
        if (labelEl) labelEl.textContent = "Preview";
        return;
      }
      const lang = (block.dataset.lang || "").toLowerCase();
      const trimmed = code.trim();
      const isSvg = lang === "svg" || (/^<svg[\s>]/i.test(trimmed) && !/<html[\s>]/i.test(trimmed));
      const previewWrap = el("div", { class: "code-preview-wrap" });
      const iframe = document.createElement("iframe");
      iframe.className = "code-preview-frame";
      iframe.setAttribute("sandbox", "allow-scripts");
      iframe.setAttribute("referrerpolicy", "no-referrer");
      iframe.srcdoc = isSvg
        ? `<!doctype html><html><body style="margin:0;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#ffffff">${code}</body></html>`
        : code;
      previewWrap.append(iframe);
      block.append(previewWrap);
      actionBtn.classList.add("active");
      actionBtn.setAttribute("aria-pressed", "true");
      if (labelEl) labelEl.textContent = "Hide";
      previewWrap.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  });

  // Topbar segmented Chat / Agent switcher synced with hidden #chat-mode-select
  const syncAgentAccessUI = (mode) => {
    const valid = ["locked", "restricted", "full_access"].includes(mode) ? mode : "restricted";
    state.agentAccessMode = valid;
    try {
      localStorage.setItem(AGENT_ACCESS_MODE_KEY, valid);
    } catch {
      // Ignore storage errors
    }
    if ($("agent-access-mode")) $("agent-access-mode").value = valid;
    for (const btn of document.querySelectorAll("#agent-access-bar [data-access-mode]")) {
      const active = btn.dataset.accessMode === valid;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  };
  syncAgentAccessUI(state.agentAccessMode);

  const ACCESS_MODE_LABELS = {
    locked: "Zamknięty (tylko odczyt)",
    restricted: "Ograniczony (zatwierdzanie zapisów)",
    full_access: "Pełny dostęp (autonomiczny katalog roboczy)",
  };
  for (const btn of document.querySelectorAll("#agent-access-bar [data-access-mode]")) {
    btn.addEventListener("click", () => {
      const nextMode = btn.dataset.accessMode;
      const changed = state.agentAccessMode !== nextMode;
      syncAgentAccessUI(nextMode);
      if (changed) {
        toast(`Uprawnienia agenta: ${ACCESS_MODE_LABELS[nextMode] || nextMode}`);
      }
      if (state.activeConvId && !state.activeAgentRunId && !state.textGenerationInFlight) {
        api
          .saveAgentSettings(state.activeConvId, {
            mode: $("chat-mode-select")?.value === "agent" ? "agent" : $("agent-mode")?.value || "chat",
            access_mode: state.agentAccessMode,
            max_steps: Number($("agent-max-steps")?.value) || null,
            protocol: $("agent-protocol")?.value || "auto",
            web_access: Boolean(state.internetEnabled),
          })
          .catch(() => {});
      }
    });
  }
  $("agent-access-mode")?.addEventListener("change", (e) => {
    syncAgentAccessUI(e.target.value);
  });

  const setChatMode = (mode, announce = false) => {
    const next = mode === "agent" ? "agent" : "chat";
    const changed = $("chat-mode-select")?.value !== next;
    if ($("chat-mode-select")) $("chat-mode-select").value = next;
    if ($("agent-access-bar")) $("agent-access-bar").hidden = next !== "agent";
    for (const btn of document.querySelectorAll("#chat-mode-switcher [data-chat-mode]")) {
      const active = btn.dataset.chatMode === next;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    const overflowModeLabel = $("overflow-mode-label");
    if (overflowModeLabel) {
      const modeKey = next === "agent" ? "chat.switch_to_chat" : "chat.switch_to_agent";
      overflowModeLabel.setAttribute("data-i18n", modeKey);
      overflowModeLabel.textContent = i18n.t(modeKey);
    }
    if (announce && changed) {
      toast(next === "agent" ? "Tryb: Agent" : "Tryb: Czat");
    }
  };
  for (const btn of document.querySelectorAll("#chat-mode-switcher [data-chat-mode]")) {
    btn.addEventListener("click", () => setChatMode(btn.dataset.chatMode, true));
  }
  $("chat-mode-select")?.addEventListener("change", (e) => setChatMode(e.target.value, false));

  // Topbar Overflow Menu (⋯)
  const setOverflowMenu = (open) => {
    const menu = $("chat-overflow-menu");
    const trigger = $("btn-chat-overflow");
    if (!menu || !trigger) return;
    menu.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
  };
  $("btn-chat-overflow")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = $("chat-overflow-menu");
    setOverflowMenu(Boolean(menu && menu.hidden));
  });
  document.addEventListener("click", (e) => {
    const wrap = $("chat-overflow-wrap");
    const menu = $("chat-overflow-menu");
    if (menu && !menu.hidden && wrap && !wrap.contains(e.target)) {
      setOverflowMenu(false);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      setOverflowMenu(false);
      const delModal = $("confirm-delete-chats-modal");
      if (delModal && !delModal.hidden) delModal.hidden = true;
    }
  });
  $("btn-overflow-toggle-mode")?.addEventListener("click", () => {
    setOverflowMenu(false);
    const cur = $("chat-mode-select")?.value === "agent" ? "chat" : "agent";
    setChatMode(cur, true);
  });
  $("btn-overflow-artifacts")?.addEventListener("click", () => {
    setOverflowMenu(false);
    $("btn-artifacts-drawer")?.click();
  });

  // Settings: Global Conversation Export & Bulk Delete
  $("btn-settings-export-all-chats")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    if (btn) btn.disabled = true;
    try {
      const payload = await api.exportAllConversations();
      if (!payload || !payload.count) {
        toast(i18n.t("settings.export_all_empty"));
        return;
      }
      const dateStamp = new Date().toISOString().slice(0, 10);
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = el("a", { href: url, download: `omnicore-conversations-${dateStamp}.json` });
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(i18n.t("settings.export_all_done", { count: payload.count }), "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  const confirmDeleteModal = $("confirm-delete-chats-modal");
  const closeConfirmDeleteModal = () => {
    if (confirmDeleteModal) confirmDeleteModal.hidden = true;
  };
  $("btn-settings-delete-all-chats")?.addEventListener("click", () => {
    if (confirmDeleteModal) confirmDeleteModal.hidden = false;
  });
  $("btn-close-confirm-delete-chats")?.addEventListener("click", closeConfirmDeleteModal);
  $("btn-cancel-delete-all-chats")?.addEventListener("click", closeConfirmDeleteModal);
  confirmDeleteModal?.addEventListener("click", (e) => {
    if (e.target === confirmDeleteModal) closeConfirmDeleteModal();
  });
  $("btn-confirm-delete-all-chats")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    if (btn) btn.disabled = true;
    try {
      stopAgentPolling();
      clearPausedGeneration();
      const res = await api.deleteAllConversations();
      state.conversations = [];
      state.activeConvId = null;
      state.activeMessages = [];
      state.activeArtifacts = [];
      state.activeAgentContext = null;
      state.lastTurnPromptTokens = 0;
      state.lastTurnGenTokens = 0;
      state.lastTurnProcessedInput = 0;
      state.lastTurnProcessedOutput = 0;
      state.lastTurnPeakContext = 0;
      state.regenVersions.clear();
      renderConversationList();
      const box = $("chat-messages");
      if (box) {
        box.textContent = "";
        box.append(
          el("div", { class: "empty-state" }, [
            el("h2", { text: i18n.t("chat.empty_title") }),
            el("p", { text: i18n.t("chat.empty_desc") }),
          ])
        );
      }
      const badge = $("artifacts-count-badge");
      if (badge) {
        badge.textContent = "0";
        badge.hidden = true;
      }
      updateContextRing({ promptTokens: 0, generatedTokens: 0 });
      closeConfirmDeleteModal();
      toast(i18n.t("settings.delete_all_done", { count: res?.deleted ?? 0 }), "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("btn-chat-pause")?.addEventListener("click", () => {
    if (state.textGenerationInFlight) {
      pauseActiveGeneration();
    } else if (state.pausedGeneration) {
      resumePausedGeneration();
    }
  });
  $("btn-chat-cancel").addEventListener("click", () => {
    if (state.activeTextJobId && state.activeTextStreamAbort) {
      // Keep the terminal partial response available for continuation.
      pauseActiveGeneration();
    } else {
      forceStopAndResetGeneration({ notify: true });
    }
  });
  $("btn-diag-refresh")?.addEventListener("click", async () => {
    const btn = $("btn-diag-refresh");
    btn.disabled = true;
    try {
      await refreshEngineDiagnostics();
      toast("Odświeżono diagnostykę", "success");
    } finally {
      btn.disabled = false;
    }
  });
  $("btn-diag-copy")?.addEventListener("click", async () => {
    const st = state.engineStatus || {};
    const lines = [
      `Engine: ${st.engine || "llama-server"}`,
      `Running: ${Boolean(st.running)} (PID: ${st.pid ?? "—"})`,
      `Model: ${st.model_path || "—"}`,
      `Context: ${st.context_size ?? "—"} | GPU Layers: ${st.gpu_layers ?? "—"} | KV: ${st.cache_type_k || "—"}/${st.cache_type_v || "—"} | CPU MoE: ${st.cpu_moe ?? "—"}`,
    ];
    if (st.last_error_code || st.last_error_detail) {
      lines.push(`Error: ${[st.last_error_code, st.last_error_detail].filter(Boolean).join(": ")}`);
    }
    const tail = Array.isArray(st.stderr_tail) && st.stderr_tail.length ? st.stderr_tail.join("\n") : "(no stderr output)";
    lines.push("--- stderr ---", tail);
    const ok = await copyTextToClipboard(lines.join("\n"));
    toast(ok ? "Skopiowano logi diagnostyczne" : "Nie udało się skopiować logów", ok ? "success" : "error");
  });
  $("btn-diag-force-stop")?.addEventListener("click", () => {
    forceStopAndResetGeneration({ notify: true, allWhenIdle: true });
  });
  document.addEventListener("click", (e) => {
    const ctxPop = $("ctx-ring-popover");
    if (ctxPop && !ctxPop.hidden && ctxAnchor && !ctxAnchor.contains(e.target)) {
      setCtxPop(false);
    }
  });
  $("btn-chat-clear")?.addEventListener("click", async () => {
    setOverflowMenu(false);
    if (!state.activeConvId) {
      toast("Brak aktywnego czatu do wyczyszczenia");
      return;
    }
    if (!state.activeMessages.length && !$("chat-messages")?.querySelector(".message")) {
      toast("Czat jest już pusty");
      return;
    }
    if (!window.confirm("Wyczyścić wszystkie wiadomości w tym czacie? Ustawienia czatu pozostaną zachowane.")) {
      return;
    }
    try {
      stopAgentPolling();
      clearPausedGeneration();
      await api.clearMessages(state.activeConvId);
      state.activeMessages = [];
      state.activeAgentContext = null;
      state.lastTurnPromptTokens = 0;
      state.lastTurnGenTokens = 0;
      state.lastTurnProcessedInput = 0;
      state.lastTurnProcessedOutput = 0;
      state.lastTurnPeakContext = 0;
      state.regenVersions.clear();
      const box = $("chat-messages");
      const conv = state.conversations.find((c) => c.id === state.activeConvId);
      box.textContent = "";
      box.append(
        el("div", { class: "empty-state" }, [
          el("h2", { text: conv?.title || i18n.t("sidebar.new_chat") }),
          el("p", { text: i18n.t("chat.empty_conv_desc") }),
        ])
      );
      updateContextRing({
        promptTokens: 0,
        generatedTokens: 0,
        totalInputTokens: 0,
        totalOutputTokens: 0,
        peakContextTokens: 0,
      });
      toast("Wyczyszczono wiadomości", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-chat-export").addEventListener("click", async () => {
    setOverflowMenu(false);
    if (!state.activeConvId) {
      toast("Brak aktywnego czatu do eksportu");
      return;
    }
    try {
      const data = await api.exportConversation(state.activeConvId);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = el("a", { href: URL.createObjectURL(blob), download: `omnicore-chat-${state.activeConvId.slice(0, 8)}.json` });
      a.click();
      toast("Wyeksportowano czat", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-chat-delete").addEventListener("click", async () => {
    setOverflowMenu(false);
    if (!state.activeConvId) {
      toast("Brak aktywnego czatu do usunięcia");
      return;
    }
    if (!window.confirm("Usunąć tę rozmowę na stałe?")) {
      return;
    }
    try {
      clearPausedGeneration();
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

  // Image Generation (Ctrl+Enter is handled centrally in setupKeyboardShortcuts to avoid double-submit)
  $("image-form").addEventListener("submit", handleImageSubmit);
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

  // Video Generation Studio
  if ($("video-form")) {
    $("video-form").addEventListener("submit", handleVideoSubmit);
    $("video-steps").addEventListener("input", () => {
      $("video-steps-val").textContent = $("video-steps").value;
    });
    $("video-cfg").addEventListener("input", () => {
      $("video-cfg-val").textContent = Number($("video-cfg").value).toFixed(1);
    });
    for (const id of ["video-width", "video-height", "video-fps", "video-frames"]) {
      $(id)?.addEventListener("input", updateVideoReadout);
    }
    $("btn-video-rand-seed").addEventListener("click", () => {
      $("video-seed").value = String(Math.floor(Math.random() * 2147483647) + 1);
    });
    $("btn-video-cancel").addEventListener("click", async () => {
      if (!state.activeVideoJobId) return;
      try {
        const rec = await api.cancelVideoGeneration(state.activeVideoJobId);
        if (state.activeVideoStreamAbort) state.activeVideoStreamAbort.abort();
        renderVideoProgress(rec);
      } catch (err) {
        toast(err.message, "error");
      }
    });
    $("btn-refresh-video-backends").addEventListener("click", refreshVideosView);
    $("video-gallery-search").addEventListener("input", loadVideoGallery);
  }

  // Audio Generation Studio (TTS, SFX, Music)
  if ($("audio-form")) {
    $("audio-form").addEventListener("submit", handleAudioSubmit);
    for (const btn of document.querySelectorAll("#audio-mode-switcher .mode-seg-btn")) {
      btn.addEventListener("click", () => setAudioMode(btn.dataset.audioMode));
    }
    $("audio-speed").addEventListener("input", () => {
      $("audio-speed-val").textContent = Number($("audio-speed").value).toFixed(2);
      updateAudioReadout();
    });
    $("audio-pitch").addEventListener("input", () => {
      $("audio-pitch-val").textContent = Number($("audio-pitch").value).toFixed(1);
    });
    $("audio-duration").addEventListener("input", () => {
      state.audioDurationUserEdited = true;
      $("audio-duration-val").textContent = Number($("audio-duration").value).toFixed(1);
      updateAudioReadout();
    });
    $("audio-guidance").addEventListener("input", () => {
      $("audio-guidance-val").textContent = Number($("audio-guidance").value).toFixed(1);
    });
    for (const id of ["audio-format", "audio-bpm"]) {
      $(id)?.addEventListener("input", updateAudioReadout);
      $(id)?.addEventListener("change", updateAudioReadout);
    }
    const audioPromptEl = $("audio-prompt");
    if (audioPromptEl) {
      const resizePrompt = () => autoResizeAudioTextarea(audioPromptEl, { minPx: 112, focusMinPx: 152, maxPx: 360 });
      audioPromptEl.addEventListener("input", resizePrompt);
      audioPromptEl.addEventListener("focus", resizePrompt);
      audioPromptEl.addEventListener("blur", resizePrompt);
    }
    const audioStyleEl = $("audio-style");
    if (audioStyleEl) {
      const resizeStyle = () => autoResizeAudioTextarea(audioStyleEl, { minPx: 44, focusMinPx: 92, maxPx: 220 });
      audioStyleEl.addEventListener("input", resizeStyle);
      audioStyleEl.addEventListener("focus", resizeStyle);
      audioStyleEl.addEventListener("blur", resizeStyle);
    }
    $("btn-audio-rand-seed").addEventListener("click", () => {
      $("audio-seed").value = String(Math.floor(Math.random() * 2147483647) + 1);
    });
    $("btn-audio-cancel").addEventListener("click", async () => {
      if (!state.activeAudioJobId) return;
      try {
        const rec = await api.cancelAudioJob(state.activeAudioJobId);
        if (state.activeAudioStreamAbort) state.activeAudioStreamAbort.abort();
        renderAudioProgress(rec);
      } catch (err) {
        toast(err.message, "error");
      }
    });
    $("btn-refresh-audio-backends").addEventListener("click", refreshAudioView);
    $("audio-backend-select")?.addEventListener("change", syncAudioExtPanelVisibility);
    $("btn-toggle-audio-ext")?.addEventListener("click", () => {
      state.audioExtBoxExpanded = !state.audioExtBoxExpanded;
      syncAudioExtPanelVisibility();
      if (!$("audio-external-config-box")?.hidden) {
        $("audio-ext-url")?.focus();
      }
    });
    $("btn-audio-ext-save")?.addEventListener("click", () => {
      saveExternalAudioConfigFrom({
        url: $("audio-ext-url")?.value || "",
        apiStyle: $("audio-ext-style")?.value || "auto",
        allowPrivate: state.audioConfig?.allow_private_network ?? false,
      });
    });
    $("audio-ext-url")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        $("btn-audio-ext-save")?.click();
      }
    });
    $("audio-history-mode-filter").addEventListener("change", loadAudioHistory);
    $("audio-history-search").addEventListener("input", loadAudioHistory);

    const featuredPlayer = $("audio-featured-player");
    const waveWrap = $("audio-waveform-wrap");
    if (featuredPlayer && waveWrap) {
      const syncWave = () => {
        const frac = featuredPlayer.duration ? featuredPlayer.currentTime / featuredPlayer.duration : 0;
        drawAudioWaveform(state.audioWaveformPeaks, frac);
      };
      featuredPlayer.addEventListener("timeupdate", syncWave);
      featuredPlayer.addEventListener("loadedmetadata", syncWave);
      featuredPlayer.addEventListener("ended", syncWave);
      waveWrap.addEventListener("click", (ev) => {
        if (!featuredPlayer.duration) return;
        const rect = waveWrap.getBoundingClientRect();
        const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
        featuredPlayer.currentTime = frac * featuredPlayer.duration;
        drawAudioWaveform(state.audioWaveformPeaks, frac);
      });
    }
  }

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
      const deletedUrl = state.lightboxImage.url;
      await api.deleteGalleryImage(state.lightboxImage.id);
      api.revokeMediaSrc(deletedUrl);
      closeLightbox();
      loadGallery();
      toast(i18n.t("lightbox.deleted_toast"));
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Models & Hugging Face
  $("btn-scan-llm").addEventListener("click", () =>
    api.scanTextModels().then(refreshModelsView).catch((err) => toast(err.message, "error"))
  );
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
      const webEnabled = Boolean($("agent-web-access").checked);
      state.internetEnabled = webEnabled;
      try {
        localStorage.setItem(INTERNET_STORAGE_KEY, webEnabled ? "1" : "0");
      } catch {
        // Ignore storage failures
      }
      if ($("btn-internet-toggle")) {
        $("btn-internet-toggle").setAttribute("aria-pressed", String(webEnabled));
      }
      await api.saveAgentSettings(state.activeConvId, {
        mode: $("agent-mode").value,
        access_mode: $("agent-access-mode")?.value || state.agentAccessMode || "restricted",
        max_steps: Number($("agent-max-steps")?.value) || null,
        protocol: $("agent-protocol").value,
        web_access: webEnabled,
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
  $("audio-config-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveExternalAudioConfigFrom({
      url: $("set-audio-ext-url")?.value || "",
      apiStyle: $("set-audio-ext-style")?.value || "auto",
      allowPrivate: Boolean($("set-audio-ext-allow-private")?.checked),
    });
  });
  $("btn-set-audio-ext-reset")?.addEventListener("click", async () => {
    await saveExternalAudioConfigFrom({ resetToEnv: true });
  });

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
      llmMaxTokens: Math.max(64, Math.min(131072, Number($("set-llm-max-tokens").value) || 4096)),
      llmPreset: $("set-llm-preset").value || "default",
      llmSystemPrompt: $("set-llm-system").value.trim(),
      imgDefaultSteps: Math.max(1, Math.min(80, Number($("set-img-steps").value) || 20)),
      imgDefaultCfg: Math.max(1, Math.min(20, Number($("set-img-cfg").value) || 7.0)),
    };
    saveJsonStorage(LOCAL_PREFS_KEY, state.localPrefs);
    applyLocalPrefsToUI();
    if (state.localPrefs.notifyComplete) {
      requestNotificationPermission();
    }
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
    const results = await Promise.allSettled([
      api.health(),
      api.getSettings(),
      api.listTextModels(),
      api.listConversations(),
      api.vramStatus(),
      api.listImageDirectories(),
    ]);
    const authErr = results.find((r) => r.status === "rejected" && r.reason?.status === 401);
    if (authErr) throw authErr.reason;
    const health = results[0].status === "fulfilled" ? results[0].value : null;
    const prefs = results[1].status === "fulfilled" ? results[1].value : null;
    const models = results[2].status === "fulfilled" ? results[2].value : [];
    const conversations = results[3].status === "fulfilled" ? results[3].value : [];
    const vram = results[4].status === "fulfilled" ? results[4].value : null;
    const imgDirs = results[5].status === "fulfilled" ? results[5].value : state.imageDirectories;
    if (!health && results[0].status === "rejected") throw results[0].reason;
    if (results[2].status === "rejected") {
      toast(results[2].reason?.message || "Failed to load models", "warning");
    }
    if (results[3].status === "rejected") {
      toast(results[3].reason?.message || "Failed to load conversations", "warning");
    }
    if (imgDirs) {
      state.imageDirectories = imgDirs;
      renderImageDirectories();
    }
    if (health?.version) {
      $("app-version").textContent = `v${health.version}`;
      $("app-version").title = `Backend API v${health.version}`;
    }
    if (prefs) await applySettingsState(prefs);
    state.textModels = Array.isArray(models) ? models : [];
    populateChatModelSelect();
    state.conversations = Array.isArray(conversations) ? conversations : [];
    if (state.conversations.length && !state.activeConvId) {
      await selectConversation(state.conversations[0].id);
    } else {
      renderConversationList();
      syncRuntimeControlsFromActive();
      syncInstructionsUI();
    }
    updateModelPill();
    updateInstructionsIndicator();
    if (vram) renderVramPill(vram);
    refreshEngineDiagnostics();
    refreshStrataStatus();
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
applyMinimalMode(loadMinimalModePref(), { persist: false });
renderShortcutsLists();
bindEvents();
boot();
