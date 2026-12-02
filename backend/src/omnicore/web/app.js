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

const state = {
  view: "chat",
  preferences: { locale: "en-US", theme: "dark", mode: "simple" },
  conversations: [],
  activeConvId: null,
  textModels: [],
  imageModels: [],
  imageEngine: null,
  gallery: [],
  vram: null,
  diagnostics: null,
  textEngines: [],
  activeTextJobId: null,
  activeImageJobId: null,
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

function setupKeyboardShortcuts() {
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("lightbox").hidden) closeLightbox();
      else closeDrawer();
      return;
    }
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "b") {
      e.preventDefault();
      $("app").classList.toggle("sidebar-collapsed");
      return;
    }
    if (mod && e.key.toLowerCase() === "k") {
      e.preventDefault();
      createNewConversation();
      setView("chat");
      $("chat-input").focus();
      return;
    }
    if (e.altKey && !mod && e.key >= "1" && e.key <= "6") {
      const views = ["chat", "images", "models", "agents", "hardware", "settings"];
      const target = views[Number(e.key) - 1];
      if (target) {
        e.preventDefault();
        setView(target);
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
    list.append(btn);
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

function updateMessageMeta(metaNode, stats, modelName) {
  const parts = [];
  if (modelName) parts.push(modelName);
  if (stats?.tokens_per_second) parts.push(`${Number(stats.tokens_per_second).toFixed(1)} tok/s`);
  if (stats?.ttft_seconds != null) parts.push(`TTFT ${Number(stats.ttft_seconds).toFixed(2)}s`);
  if (stats?.output_tokens != null) parts.push(`${stats.output_tokens} tok`);
  if (stats?.execution_device) parts.push(stats.execution_device);
  if (stats?.error_code) parts.push(`Error: ${stats.error_code}`);
  metaNode.textContent = parts.join(" · ");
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

async function selectConversation(convId) {
  state.activeConvId = convId;
  renderConversationList();
  closeDrawer();
  const box = $("chat-messages");
  box.textContent = "";
  try {
    const [conv, messages] = await Promise.all([
      api.listConversations().then((list) => list.find((c) => c.id === convId)),
      api.listMessages(convId),
    ]);
    if (conv?.model_id) {
      $("chat-model-select").value = conv.model_id;
    }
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

  if (!state.activeConvId) {
    const conv = await api.createConversation({ title: content.slice(0, 48), model_id: modelId });
    state.conversations.unshift(conv);
    state.activeConvId = conv.id;
    renderConversationList();
  }

  const mode = $("chat-mode-select").value;
  input.value = "";
  input.style.height = "auto";

  const box = $("chat-messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();

  box.append(buildMessageElement({ role: "user", content }));

  if (mode === "agent") {
    try {
      await api.saveAgentSettings(state.activeConvId, {
        mode: "agent",
        max_steps: Number($("agent-max-steps").value) || 8,
        protocol: $("agent-protocol").value || "auto",
        web_access: $("agent-web-access").checked,
      });
      const run = await api.submitAgentRun(state.activeConvId, { content, model_id: modelId });
      toast(`Agent run started (${run.id.slice(0, 8)})`, "success");
      box.append(
        buildMessageElement({
          role: "assistant",
          content: `Agent run ${run.id.slice(0, 8)} queued. Inspect steps & approvals in the Agents tab.`,
        })
      );
      box.scrollTop = box.scrollHeight;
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
    const job = await api.submitGeneration(state.activeConvId, {
      content,
      model_id: modelId,
      request_key: makeRequestKey(),
    });
    state.activeTextJobId = job.id;

    const controller = new AbortController();
    state.activeTextStreamAbort = controller;
    await api.streamSSE(
      `/api/v1/text/generations/${encodeURIComponent(job.id)}/stream?cancel_on_disconnect=false`,
      (snap) => {
        scheduleStreamUpdate(snap);
        if (["completed", "failed", "cancelled", "interrupted"].includes(snap.state)) {
          flushStreamFrame();
          if (snap.state === "failed" && snap.error_code) {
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

function renderImagePresets(presets = []) {
  const wrap = $("img-presets");
  wrap.textContent = "";
  const tierKeys = {
    low: "images.tier_low",
    balanced: "images.tier_balanced",
    "8gb_max": "images.tier_8gb_max",
  };
  for (const p of presets) {
    const btn = el(
      "button",
      {
        type: "button",
        class: "preset-btn",
        "data-preset-id": p.id,
        onclick: () => {
          $("img-width").value = p.width;
          $("img-height").value = p.height;
          $("img-steps").value = p.recommended_steps;
          $("img-steps-val").textContent = String(p.recommended_steps);
          $("img-vae-tiling").checked = Boolean(p.recommended_vae_tiling || p.width * p.height >= 768 * 768);
          $("img-res-readout").textContent = `${p.width} × ${p.height}`;
          for (const b of wrap.querySelectorAll(".preset-btn")) {
            b.classList.toggle("active", b.dataset.presetId === p.id);
          }
        },
      },
      [
        el("span", { class: "preset-dims", text: `${p.width} × ${p.height}` }),
        el("span", { class: "preset-tier", text: i18n.t(tierKeys[p.vram_tier] || p.vram_tier) }),
      ]
    );
    if (p.width === Number($("img-width").value) && p.height === Number($("img-height").value)) {
      btn.classList.add("active");
    }
    wrap.append(btn);
  }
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
  $("img-progress-bar").style.transform = `scaleX(${pct})`;
  $("img-progress-aria").setAttribute("aria-valuenow", String(Math.round(pct * 100)));
  $("img-progress-metrics").textContent = `${job.current_step}/${job.total_steps} · ${Number(
    job.elapsed_seconds || 0
  ).toFixed(1)}s`;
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

async function refreshImagesView() {
  try {
    const [engine, models] = await Promise.all([api.imageEngines(), api.listImageModels()]);
    state.imageEngine = engine;
    state.imageModels = models;

    const sub = $("sd-engine-subtitle");
    if (engine.info.available) {
      sub.textContent = i18n.t("images.engine_ready", {
        device: engine.cuda_supported ? "CUDA" : "CPU",
        version: engine.info.version || "ready",
      });
    } else {
      sub.textContent = i18n.t("images.engine_missing");
    }

    renderImagePresets(engine.presets);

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
        modelSel.append(
          el("option", {
            value: m.id,
            text: `${m.name} (${m.format.toUpperCase()} · ${formatBytes(m.size_bytes)})`,
          })
        );
      }
      if (prevModel && models.some((m) => m.id === prevModel)) modelSel.value = prevModel;
    }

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
    return;
  }
  for (const m of state.textModels) {
    sel.append(el("option", { value: m.id, text: `${m.name} (${m.backend})` }));
  }
  if (current && state.textModels.some((m) => m.id === current)) {
    sel.value = current;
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
    for (const d of downloads.slice(0, 6)) {
      const pct = d.total_bytes ? Math.round((d.downloaded_bytes / d.total_bytes) * 100) : 0;
      dlList.append(
        el("div", { class: "list-row" }, [
          el("div", { class: "list-row-main" }, [
            el("span", { class: "list-row-title", text: `${d.repository} / ${d.filename}` }),
            el("span", { class: "list-row-sub", text: `${d.state} · ${pct}% (${formatBytes(d.downloaded_bytes)})` }),
          ]),
          d.state === "running" || d.state === "queued"
            ? el("button", {
                type: "button",
                class: "btn btn-sm btn-danger",
                text: "Cancel",
                onclick: () => api.cancelDownload(d.id).then(refreshModelsView),
              })
            : null,
        ])
      );
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

/* ---------- Agents View ---------- */

async function refreshAgentsView() {
  if (!state.activeConvId) {
    $("agent-folders-list").textContent = "Select or create a conversation first.";
    $("agent-runs-list").textContent = "";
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
      fList.append(el("p", { class: "muted-text", text: "No folders shared with this conversation." }));
    } else {
      for (const g of folders) {
        fList.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: g.path }),
              el("span", { class: "list-row-sub", text: g.allow_write ? "read/write" : "read-only" }),
            ]),
            el("button", {
              type: "button",
              class: "btn btn-sm btn-danger",
              text: "Revoke",
              onclick: () => api.revokeAgentFolder(state.activeConvId, g.id).then(refreshAgentsView),
            }),
          ])
        );
      }
    }

    const rList = $("agent-runs-list");
    rList.textContent = "";
    if (!runs.length) {
      rList.append(el("p", { class: "muted-text", text: "No agent runs in this conversation yet." }));
    } else {
      for (const run of runs.slice(0, 15)) {
        const actions = [];
        if (!["completed", "failed", "cancelled", "interrupted"].includes(run.state)) {
          actions.push(
            el("button", {
              type: "button",
              class: "btn btn-sm btn-danger",
              text: "Cancel",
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
              text: "Approve Write",
              onclick: () =>
                api.approveAgentStep(run.id, pendingStep.id, pendingStep.proposal.id, true).then(refreshAgentsView),
            }),
            el("button", {
              type: "button",
              class: "btn btn-sm btn-ghost",
              text: "Reject",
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
                text: `${(run.steps || []).length} steps${run.error_code ? ` · ${run.error_code}` : ""}`,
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
  if (state.view === "images") refreshImagesView();
  if (state.view === "models") refreshModelsView();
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
    try {
      const vram = await api.unloadVram();
      renderVramPill(vram);
      toast("GPU VRAM released", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  $("btn-quick-unload").addEventListener("click", doUnloadAll);
  $("btn-vram-unload-all").addEventListener("click", doUnloadAll);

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
  $("img-width").addEventListener("input", () => {
    $("img-res-readout").textContent = `${$("img-width").value} × ${$("img-height").value}`;
  });
  $("img-height").addEventListener("input", () => {
    $("img-res-readout").textContent = `${$("img-width").value} × ${$("img-height").value}`;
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
    $("img-res-readout").textContent = `${img.width} × ${img.height}`;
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
  $("hf-search-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = $("hf-query").value.trim();
    if (!q) return;
    const out = $("hf-results");
    out.textContent = "Searching Hugging Face…";
    try {
      const repos = await api.hfSearch(q);
      out.textContent = "";
      for (const r of repos.slice(0, 8)) {
        out.append(
          el("div", { class: "list-row" }, [
            el("div", { class: "list-row-main" }, [
              el("span", { class: "list-row-title", text: r.id }),
              el("span", { class: "list-row-sub", text: r.lastModified || "" }),
            ]),
            el("button", {
              type: "button",
              class: "btn btn-sm btn-ghost",
              text: "Files",
              onclick: async () => {
                try {
                  const files = await api.hfFiles(r.id);
                  const gguf = files.find((f) => f.filename.endsWith(".gguf"));
                  if (!gguf) {
                    toast("No single-file GGUF found in repository", "error");
                    return;
                  }
                  await api.startDownload({
                    repository: r.id,
                    filename: gguf.filename,
                    revision: gguf.revision || "main",
                    confirmed: true,
                    expected_size: gguf.size_bytes,
                  });
                  toast(`Downloading ${gguf.filename}`, "success");
                  refreshModelsView();
                } catch (err) {
                  toast(err.message, "error");
                }
              },
            }),
          ])
        );
      }
    } catch (err) {
      out.textContent = "";
      toast(err.message, "error");
    }
  });

  // Agents
  $("agent-settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeConvId) return toast("Select a conversation first", "error");
    try {
      await api.saveAgentSettings(state.activeConvId, {
        mode: $("agent-mode").value,
        max_steps: Number($("agent-max-steps").value) || 8,
        protocol: $("agent-protocol").value,
        web_access: $("agent-web-access").checked,
      });
      toast("Agent settings saved", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("agent-folder-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeConvId) return toast("Select a conversation first", "error");
    const path = $("agent-folder-path").value.trim();
    if (!path) return;
    try {
      await api.grantAgentFolder(state.activeConvId, path);
      $("agent-folder-path").value = "";
      toast("Folder access granted", "success");
      refreshAgentsView();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-refresh-agents").addEventListener("click", refreshAgentsView);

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
      toast("Settings saved", "success");
    } catch (err) {
      toast(err.message, "error");
    }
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
    const [health, prefs, models, conversations, vram] = await Promise.all([
      api.health(),
      api.getSettings(),
      api.listTextModels(),
      api.listConversations(),
      api.vramStatus(),
    ]);
    $("app-version").textContent = "v1.1.0";
    $("app-version").title = `Backend API v${health.version}`;
    await applySettingsState(prefs);
    state.textModels = models;
    populateChatModelSelect();
    state.conversations = conversations;
    if (conversations.length && !state.activeConvId) {
      await selectConversation(conversations[0].id);
    } else {
      renderConversationList();
    }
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
bindEvents();
boot();
