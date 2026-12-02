/**
 * Lightweight i18n helper synced with OmniCore backend /api/v1/locales/{locale}.
 */

const FALLBACK = {
  "nav.chat": "Chat",
  "nav.images": "Images",
  "nav.models": "Models",
  "nav.agents": "Agents",
  "nav.hardware": "Hardware",
  "nav.settings": "Settings",
  "chat.conversations": "Conversations",
  "vram.free": "Free VRAM",
  "images.title": "Image Generation",
  "settings.language": "Language",
  "settings.theme": "Theme",
  "settings.mode": "Interface mode",
  "settings.save": "Save settings",
};

const PL_EXTRA = {
  "nav.agents": "Agenci",
  "chat.conversations": "Rozmowy",
  "vram.free": "Zwolnij VRAM",
  "images.title": "Generowanie Obrazów",
};

export class I18n {
  constructor() {
    this.locale = "en-US";
    this.messages = { ...FALLBACK };
  }

  apply(locale, catalog = {}) {
    this.locale = locale || "en-US";
    const extras = this.locale.startsWith("pl") ? PL_EXTRA : {};
    this.messages = { ...FALLBACK, ...extras, ...catalog };
    document.documentElement.lang = this.locale.slice(0, 2);
    for (const el of document.querySelectorAll("[data-i18n]")) {
      const key = el.getAttribute("data-i18n");
      if (key && this.messages[key]) {
        el.textContent = this.messages[key];
      }
    }
  }

  t(key, fallback) {
    return this.messages[key] || fallback || key;
  }
}
