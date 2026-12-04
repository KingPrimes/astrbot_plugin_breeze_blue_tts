import { showHistory } from "./history.js";
import { createSettings } from "./settings.js";
import { createVoiceLibrary, notice, voiceDetail } from "./voices.js";

const bridge = window.AstrBotPluginView;
const byId = id => document.getElementById(id);
const voiceId = byId("voice-id");
const previewText = byId("text");
const audio = byId("audio");
const status = byId("status");
const previewButton = byId("preview-button");
const saveButton = byId("save-button");
const dialog = byId("voice-picker");
const names = new Map();
let configured = false;
let defaultVoice = "";
let previewChars = 300;
let busy = false;
let audioUrl = "";
let chooseDefault;

function voiceLabel(id) {
  return names.get(id)?.name || id;
}

function remember(voices) {
  for (const voice of voices) names.set(voice.voice_id, voice);
  refreshControls();
}

const catalog = createVoiceLibrary(byId("catalog"), bridge, voice => selectVoice(voice.voice_id), remember);
const picker = createVoiceLibrary(byId("picker-catalog"), bridge, voice => {
  chooseDefault(voice);
  dialog.close();
}, remember);
const settings = createSettings(bridge, (selected, onSelect) => {
  chooseDefault = onSelect;
  picker.select(selected);
  dialog.showModal();
  picker.load();
}, voiceLabel, (result, keyChanged) => applyState(result.audition, keyChanged));

function refreshControls() {
  const id = voiceId.value.trim();
  const valid = /^[A-Za-z0-9_-]{1,128}$/.test(id);
  previewButton.disabled = busy || !configured || !valid;
  saveButton.disabled = busy || !configured || !valid || id === defaultVoice;
  byId("default-voice").textContent = voiceLabel(defaultVoice) || "未设置";
  byId("selected-name").textContent = voiceLabel(id) || "请选择音色";
  const selected = names.get(id);
  byId("selected-detail").textContent = selected?.name ? voiceDetail(selected) : "";
  catalog.select(id);
  const length = Array.from(previewText.value.trim()).length;
  const counter = byId("preview-limit");
  counter.textContent = `${length} / ${previewChars} 字符`;
  counter.dataset.error = String(length > previewChars);
}

function applyState(state, keyChanged = false) {
  const previous = defaultVoice;
  const wasConfigured = configured;
  configured = state.configured;
  defaultVoice = state.voice_id;
  previewChars = state.preview_chars;
  byId("preview-format").textContent = state.preview_format.split("_")[0].toUpperCase();
  byId("connection").hidden = configured;
  if (!voiceId.value.trim() || voiceId.value.trim() === previous) selectVoice(defaultVoice);
  catalog.setEnabled(configured);
  picker.setEnabled(configured);
  if (configured && (!wasConfigured || keyChanged)) catalog.load();
  refreshControls();
}

function clearAudio() {
  audio.removeAttribute("src");
  audio.load();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = "";
  audio.hidden = true;
}

function selectVoice(id) {
  if (voiceId.value !== id) {
    voiceId.value = id;
    clearAudio();
    notice(status);
  }
  refreshControls();
}

async function run(message, operation) {
  if (busy) return;
  busy = true;
  refreshControls();
  notice(status, message);
  try {
    await operation();
  } catch (error) {
    notice(status, error.message || "操作失败，请稍后重试。", true);
  } finally {
    busy = false;
    refreshControls();
  }
}

const tabs = [...document.querySelectorAll("[data-tab]")];
let currentTab = "audition";

function showView(target) {
  if (currentTab === target) return;
  currentTab = target;
  for (const tab of tabs) {
    const selected = tab.dataset.tab === target;
    tab.setAttribute("aria-pressed", String(selected));
    byId(`${tab.dataset.tab}-view`).hidden = !selected;
  }
  if (target !== "audition") audio.pause();
  showHistory(target === "history");
  if (target === "settings") settings.load();
}

for (const tab of tabs) tab.addEventListener("click", () => showView(tab.dataset.tab));
for (const button of document.querySelectorAll("[data-open-view]")) {
  button.addEventListener("click", () => {
    const target = button.dataset.openView;
    showView(target);
    tabs.find(tab => tab.dataset.tab === target).focus();
  });
}

voiceId.addEventListener("input", () => {
  clearAudio();
  notice(status);
  refreshControls();
});
previewText.addEventListener("input", refreshControls);
byId("preview-form").addEventListener("submit", event => {
  event.preventDefault();
  if (previewButton.disabled) return;
  const text = previewText.value.trim();
  if (!text || Array.from(text).length > previewChars) {
    notice(status, `试听文本须为 1 至 ${previewChars} 字符。`, true);
    return;
  }
  const voice = voiceId.value.trim();
  clearAudio();
  run("正在合成试听语音…", async () => {
    const result = await bridge.apiPost("preview", {
      voice_id: voice, text, instructions: byId("instructions").value,
    });
    if (voice !== voiceId.value.trim()) return;
    const bytes = Uint8Array.from(atob(result.audio), char => char.charCodeAt(0));
    audioUrl = URL.createObjectURL(new Blob([bytes], { type: result.mime || "audio/mpeg" }));
    audio.src = audioUrl;
    audio.hidden = false;
    if (result.history_saved === false) {
      notice(status, "试听已生成，保存到历史失败。", true);
    } else {
      notice(status, result.history_saved === null ? "试听已生成，已按配置跳过归档。" : "试听已生成。");
    }
  });
});
saveButton.addEventListener("click", () => {
  const selected = voiceId.value.trim();
  run("正在保存默认音色…", async () => {
    const result = await bridge.apiPost("default-voice", { voice_id: selected });
    defaultVoice = result.voice_id;
    settings.syncVoice(defaultVoice);
    notice(status, "全局默认音色已保存。");
  });
});
audio.addEventListener("error", () => {
  if (audioUrl) notice(status, "浏览器无法播放这段试听语音。", true);
});

async function initialize() {
  catalog.setEnabled(false);
  picker.setEnabled(false);
  const stateStatus = byId("state-status");
  notice(stateStatus, "正在连接 AstrBot…");
  try {
    if (!bridge) throw new Error("请从 AstrBot 插件详情页打开 Breeze Blue TTS。");
    await bridge.ready();
    const state = await bridge.apiGet("state");
    catalog.setLanguages(state.languages);
    picker.setLanguages(state.languages);
    applyState(state);
    notice(stateStatus);
  } catch (error) {
    notice(stateStatus, error.message || "无法读取插件状态。", true);
  }
}

initialize();
