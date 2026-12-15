/**
 * OmniCore v1.4.0 API client (REST, SSE, WebSocket) with Bearer token support.
 */

const TOKEN_STORAGE_KEY = "omnicore.api_token";

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message || code || `HTTP ${status}`);
    this.status = status;
    this.code = code || "unknown_error";
  }
}

export class OmniClient {
  constructor({ onUnauthorized } = {}) {
    this.onUnauthorized = onUnauthorized || (() => {});
    this._blobCache = new Map();
  }

  getToken() {
    try {
      return sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
    } catch {
      return "";
    }
  }

  setToken(token) {
    try {
      if (token && token.trim()) {
        sessionStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
      } else {
        sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      }
    } catch {
      // Ignore storage failures in restricted contexts
    }
  }

  headers(extra = {}) {
    const h = { ...extra };
    const token = this.getToken();
    if (token) {
      h["Authorization"] = `Bearer ${token}`;
    }
    return h;
  }

  async request(path, { method = "GET", body = undefined, headers = {}, signal = undefined } = {}) {
    const reqHeaders = this.headers(headers);
    if (body !== undefined && !reqHeaders["Content-Type"]) {
      reqHeaders["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, {
      method,
      headers: reqHeaders,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
    if (resp.status === 401) {
      this.onUnauthorized();
      throw new ApiError(401, "unauthorized", "Authentication required");
    }
    if (!resp.ok) {
      let code = "internal_error";
      let msg = resp.statusText;
      try {
        const data = await resp.json();
        if (data?.error) {
          code = data.error.code || code;
          msg = data.error.message || msg;
          if (data.error.detail) {
            msg = `${msg} (${data.error.detail})`;
          }
        } else if (data?.detail) {
          if (typeof data.detail === "string") {
            msg = `${msg} (${data.detail})`;
          } else if (Array.isArray(data.detail)) {
            const parts = data.detail
              .slice(0, 4)
              .map((d) => {
                const loc = Array.isArray(d.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
                return loc ? `${loc}: ${d.msg || d.type || "invalid"}` : String(d.msg || d.type || "invalid");
              })
              .join("; ");
            if (parts) msg = `${msg} (${parts})`;
          }
        }
      } catch {
        // Fallback to HTTP status text
      }
      throw new ApiError(resp.status, code, msg);
    }
    if (resp.status === 204) return null;
    const ct = resp.headers.get("content-type") || "";
    return ct.includes("application/json") ? resp.json() : resp.text();
  }

  // Core
  health() { return this.request("/api/v1/health"); }
  getSettings() { return this.request("/api/v1/settings"); }
  saveSettings(prefs) { return this.request("/api/v1/settings", { method: "PUT", body: prefs }); }
  getLocale(locale) { return this.request(`/api/v1/locales/${encodeURIComponent(locale)}`); }
  listBackends() { return this.request("/api/v1/backends"); }

  // VRAM Orchestrator
  vramStatus() { return this.request("/api/v1/vram/status"); }
  updateVramConfig(cfg) { return this.request("/api/v1/vram/config", { method: "PUT", body: cfg }); }
  unloadVram() { return this.request("/api/v1/vram/unload", { method: "POST" }); }

  // Text / LLM
  textDiagnostics() { return this.request("/api/v1/text/diagnostics"); }
  llamaServerStatus() { return this.request("/api/v1/text/llama-server/status"); }
  textEngines() { return this.request("/api/v1/text/engines"); }
  listTextModels() { return this.request("/api/v1/text/models"); }
  scanTextModels() { return this.request("/api/v1/text/models/scan", { method: "POST" }); }
  syncOllama() { return this.request("/api/v1/text/models/sync-ollama", { method: "POST" }); }
  loadTextModel(id, params = {}) {
    return this.request(`/api/v1/text/models/${encodeURIComponent(id)}/load`, { method: "POST", body: params });
  }
  unloadTextModel(id) {
    return this.request(`/api/v1/text/models/${encodeURIComponent(id)}/unload`, { method: "POST" });
  }
  setModelGpu(id, body) {
    return this.request(`/api/v1/text/models/${encodeURIComponent(id)}/gpu`, { method: "PUT", body });
  }
  deleteTextModel(id, deleteFile = false, confirmName = null) {
    return this.request(`/api/v1/text/models/${encodeURIComponent(id)}`, {
      method: "DELETE",
      body: { delete_file: deleteFile, confirm_name: confirmName },
    });
  }
  strataStatus() {
    return this.request("/api/v1/text/strata/status");
  }
  strataStart(body = {}) {
    return this.request("/api/v1/text/strata/start", { method: "POST", body });
  }
  strataStop() {
    return this.request("/api/v1/text/strata/stop", { method: "POST" });
  }
  syncStrata() {
    return this.request("/api/v1/text/models/sync-strata", { method: "POST" });
  }

  // Hugging Face & Downloads
  hfSearch(query, sort = "downloads") {
    return this.request(
      `/api/v1/text/huggingface/search?query=${encodeURIComponent(query)}&sort=${encodeURIComponent(sort)}`
    );
  }
  hfFiles(repository) {
    return this.request(`/api/v1/text/huggingface/files?repository=${encodeURIComponent(repository)}`);
  }
  startDownload(body) {
    return this.request("/api/v1/text/downloads", { method: "POST", body });
  }
  listDownloads() { return this.request("/api/v1/text/downloads"); }
  cancelDownload(id) { return this.request(`/api/v1/text/downloads/${encodeURIComponent(id)}/cancel`, { method: "POST" }); }
  resumeDownload(id) { return this.request(`/api/v1/text/downloads/${encodeURIComponent(id)}/resume`, { method: "POST" }); }

  // Conversations & Text Generations
  listConversations(query = "") {
    return this.request(`/api/v1/text/conversations?query=${encodeURIComponent(query)}`);
  }
  createConversation(body = {}) {
    return this.request("/api/v1/text/conversations", { method: "POST", body });
  }
  updateConversation(id, body) {
    return this.request(`/api/v1/text/conversations/${encodeURIComponent(id)}`, { method: "PATCH", body });
  }
  deleteConversation(id) {
    return this.request(`/api/v1/text/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
  }
  deleteAllConversations() {
    return this.request("/api/v1/text/conversations", { method: "DELETE" });
  }
  exportConversation(id) {
    return this.request(`/api/v1/text/conversations/${encodeURIComponent(id)}/export`);
  }
  exportAllConversations() {
    return this.request("/api/v1/text/conversations/export-all");
  }
  listMessages(id) {
    return this.request(`/api/v1/text/conversations/${encodeURIComponent(id)}/messages`);
  }
  clearMessages(conversationId) {
    return this.request(
      `/api/v1/text/conversations/${encodeURIComponent(conversationId)}/messages`,
      { method: "DELETE" }
    );
  }
  updateMessage(conversationId, messageId, body) {
    return this.request(
      `/api/v1/text/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}`,
      { method: "PATCH", body }
    );
  }
  deleteMessage(conversationId, messageId, truncateAfter = false) {
    const q = truncateAfter ? "?truncate_after=true" : "";
    return this.request(
      `/api/v1/text/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}${q}`,
      { method: "DELETE" }
    );
  }
  branchConversation(conversationId, body = {}) {
    return this.request(
      `/api/v1/text/conversations/${encodeURIComponent(conversationId)}/branch`,
      { method: "POST", body }
    );
  }
  submitGeneration(conversationId, body, signal = undefined) {
    return this.request(`/api/v1/text/conversations/${encodeURIComponent(conversationId)}/generations`, {
      method: "POST",
      body,
      signal,
    });
  }
  cancelGeneration(jobId) {
    return this.request(`/api/v1/text/generations/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  }
  cancelActiveGenerations() {
    return this.request("/api/v1/text/generations/cancel-active", { method: "POST" });
  }

  // Code Artifacts
  listArtifacts(conversationId, includeContent = false) {
    const q = includeContent ? "?include_content=true" : "";
    return this.request(`/api/v1/conversations/${encodeURIComponent(conversationId)}/artifacts${q}`);
  }
  getArtifact(conversationId, artifactId) {
    return this.request(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/artifacts/${encodeURIComponent(artifactId)}`
    );
  }
  createArtifact(conversationId, body) {
    return this.request(`/api/v1/conversations/${encodeURIComponent(conversationId)}/artifacts`, {
      method: "POST",
      body,
    });
  }
  patchArtifact(conversationId, artifactId, body) {
    return this.request(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/artifacts/${encodeURIComponent(artifactId)}`,
      { method: "PATCH", body }
    );
  }
  deleteArtifact(conversationId, artifactId) {
    return this.request(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/artifacts/${encodeURIComponent(artifactId)}`,
      { method: "DELETE" }
    );
  }

  // Agents
  getAgentSettings(convId) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/settings`);
  }
  saveAgentSettings(convId, body) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/settings`, {
      method: "PUT",
      body,
    });
  }
  listAgentFolders(convId) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/folders`);
  }
  grantAgentFolder(convId, path, allowWrite = true) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/folders`, {
      method: "POST",
      body: { path, confirmed: true, allow_write: Boolean(allowWrite), subfolders: true, persistent: true },
    });
  }
  revokeAgentFolder(convId, grantId) {
    return this.request(
      `/api/v1/agents/conversations/${encodeURIComponent(convId)}/folders/${encodeURIComponent(grantId)}`,
      { method: "DELETE" }
    );
  }
  submitAgentRun(convId, body) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/runs`, {
      method: "POST",
      body,
    });
  }
  retryAgentRun(runId, parameters = null) {
    return this.request(`/api/v1/agents/runs/${encodeURIComponent(runId)}/retry`, {
      method: "POST",
      body: parameters ? { parameters } : {},
    });
  }
  listAgentRuns(convId) {
    return this.request(`/api/v1/agents/conversations/${encodeURIComponent(convId)}/runs`);
  }
  getAgentRun(runId) {
    return this.request(`/api/v1/agents/runs/${encodeURIComponent(runId)}`);
  }
  cancelAgentRun(runId) {
    return this.request(`/api/v1/agents/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
  }
  approveAgentStep(runId, stepId, proposalId, approved) {
    return this.request(
      `/api/v1/agents/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}/approval`,
      { method: "POST", body: { proposal_id: proposalId, approved } }
    );
  }
  async webSearch(query, maxResults = 5, { timeoutMs = 15000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await this.request("/api/v1/agents/web-search", {
        method: "POST",
        body: { query, max_results: maxResults },
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timer);
    }
  }
  extractAttachment({ filename, content_type = "application/pdf", data_base64 }) {
    return this.request("/api/v1/attachments/extract", {
      method: "POST",
      body: { filename, content_type, data_base64 },
    });
  }

  // Safe directory browser for Agents folder picker
  browseDirectories(path = "") {
    const q = path ? `?path=${encodeURIComponent(path)}` : "";
    return this.request(`/api/v1/files/browse${q}`);
  }

  // Image Generation
  imageEngines() { return this.request("/api/v1/images/engines"); }
  listImageDirectories() { return this.request("/api/v1/images/directories"); }
  addImageDirectory(path) {
    return this.request("/api/v1/images/directories", { method: "POST", body: { path } });
  }
  removeImageDirectory(path) {
    return this.request(`/api/v1/images/directories?path=${encodeURIComponent(path)}`, { method: "DELETE" });
  }
  listImageModels() { return this.request("/api/v1/images/models"); }
  scanImageModels() { return this.request("/api/v1/images/models/scan", { method: "POST" }); }
  importImageModel(pathOrPayload) {
    const body = typeof pathOrPayload === "string" ? { path: pathOrPayload } : pathOrPayload;
    return this.request("/api/v1/images/models/import", { method: "POST", body });
  }
  updateImageModel(id, body) {
    return this.request(`/api/v1/images/models/${encodeURIComponent(id)}`, { method: "PUT", body });
  }
  deleteImageModel(id) {
    return this.request(`/api/v1/images/models/${encodeURIComponent(id)}`, { method: "DELETE" });
  }
  submitImageGeneration(body) {
    return this.request("/api/v1/images/generations", { method: "POST", body });
  }
  listImageGenerations() { return this.request("/api/v1/images/generations"); }
  cancelImageGeneration(jobId) {
    return this.request(`/api/v1/images/generations/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  }
  listGallery(query = "") {
    return this.request(`/api/v1/images/gallery?query=${encodeURIComponent(query)}`);
  }
  deleteGalleryImage(id) {
    return this.request(`/api/v1/images/gallery/${encodeURIComponent(id)}`, { method: "DELETE" });
  }
  imageStats() { return this.request("/api/v1/images/stats"); }

  // Video Generation
  videoBackends() { return this.request("/api/v1/videos/backends"); }
  videoPresets() { return this.request("/api/v1/videos/presets"); }
  submitVideoGeneration(body) {
    return this.request("/api/v1/videos/generations", { method: "POST", body });
  }
  listVideoGenerations() { return this.request("/api/v1/videos/generations"); }
  cancelVideoGeneration(jobId) {
    return this.request(`/api/v1/videos/generations/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  }
  listVideoGallery(query = "") {
    return this.request(`/api/v1/videos/gallery?query=${encodeURIComponent(query)}`);
  }
  deleteGalleryVideo(id) {
    return this.request(`/api/v1/videos/gallery/${encodeURIComponent(id)}`, { method: "DELETE" });
  }
  videoStats() { return this.request("/api/v1/videos/stats"); }

  // Audio Generation (TTS, SFX, Music)
  audioCapabilities() { return this.request("/api/v1/audio/capabilities"); }
  getAudioConfig() { return this.request("/api/v1/audio/config"); }
  saveAudioConfig(body) {
    return this.request("/api/v1/audio/config", { method: "PUT", body });
  }
  submitAudioJob(body) {
    return this.request("/api/v1/audio/jobs", { method: "POST", body });
  }
  listAudioJobs({ mode = "", state = "", query = "", limit = 50 } = {}) {
    const params = new URLSearchParams();
    if (mode) params.set("mode", mode);
    if (state) params.set("state", state);
    if (query) params.set("query", query);
    params.set("limit", String(limit));
    return this.request(`/api/v1/audio/jobs?${params.toString()}`);
  }
  getAudioJob(jobId) {
    return this.request(`/api/v1/audio/jobs/${encodeURIComponent(jobId)}`);
  }
  cancelAudioJob(jobId) {
    return this.request(`/api/v1/audio/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  }
  deleteAudioJob(jobId) {
    return this.request(`/api/v1/audio/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
  }
  audioStats() { return this.request("/api/v1/audio/stats"); }

  // Authenticated media URL loader (uses bounded blob URL cache when Bearer token is configured)
  async resolveImageSrc(url) {
    if (!this.getToken()) return url;
    if (this._blobCache.has(url)) {
      const existing = this._blobCache.get(url);
      this._blobCache.delete(url);
      this._blobCache.set(url, existing);
      return existing;
    }
    const resp = await fetch(url, { headers: this.headers() });
    if (!resp.ok) return url;
    const blob = await resp.blob();
    const objUrl = URL.createObjectURL(blob);
    this._blobCache.set(url, objUrl);
    if (this._blobCache.size > 80) {
      const oldestKey = this._blobCache.keys().next().value;
      const oldestVal = this._blobCache.get(oldestKey);
      this._blobCache.delete(oldestKey);
      if (oldestVal) URL.revokeObjectURL(oldestVal);
    }
    return objUrl;
  }
  resolveMediaSrc(url) { return this.resolveImageSrc(url); }
  revokeMediaSrc(url) {
    if (!url || !this._blobCache.has(url)) return;
    const objUrl = this._blobCache.get(url);
    this._blobCache.delete(url);
    if (objUrl) URL.revokeObjectURL(objUrl);
  }

  // Streaming SSE via fetch (works with Authorization header unlike native EventSource)
  async streamSSE(path, onEvent, signal) {
    const resp = await fetch(path, {
      headers: this.headers({ Accept: "text/event-stream" }),
      signal,
    });
    if (resp.status === 401) {
      this.onUnauthorized();
      throw new ApiError(401, "unauthorized", "Authentication required");
    }
    if (!resp.ok || !resp.body) {
      throw new ApiError(resp.status, "stream_failed", resp.statusText);
    }
    const dispatchBlock = (block) => {
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith("data: ")) {
          try {
            onEvent(JSON.parse(line.slice(6)));
          } catch {
            // Ignore malformed frames
          }
        }
      }
    };
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split(/\r?\n\r?\n/);
        buffer = parts.pop() || "";
        for (const block of parts) {
          dispatchBlock(block);
        }
      }
      buffer += decoder.decode();
      if (buffer.trim()) dispatchBlock(buffer);
    } finally {
      reader.releaseLock();
    }
  }

  // WebSocket event stream (/api/v1/events)
  connectEvents({ onMessage, onStatus }) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/api/v1/events`;
    const token = this.getToken();
    const protocols = token ? ["omnicore.v1", `bearer.${token}`] : ["omnicore.v1"];
    let ws = null;
    let closed = false;
    let retryMs = 1000;
    let retryTimer = null;

    const open = () => {
      retryTimer = null;
      if (closed) return;
      onStatus("connecting");
      ws = new WebSocket(url, protocols);
      ws.onopen = () => {
        retryMs = 1000;
        onStatus("connected");
      };
      ws.onmessage = (ev) => {
        try {
          onMessage(JSON.parse(ev.data));
        } catch {
          // Ignore malformed JSON
        }
      };
      ws.onclose = (ev) => {
        onStatus("disconnected");
        if (ev.code === 4401) {
          this.onUnauthorized();
          return;
        }
        if (!closed) {
          retryTimer = setTimeout(open, retryMs);
          retryMs = Math.min(10000, retryMs * 1.5);
        }
      };
      ws.onerror = () => {
        onStatus("disconnected");
      };
    };

    open();
    return {
      close() {
        closed = true;
        if (retryTimer !== null) {
          clearTimeout(retryTimer);
          retryTimer = null;
        }
        if (ws) ws.close();
      },
    };
  }
}
