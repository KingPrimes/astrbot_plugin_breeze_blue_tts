const bridge = window.AstrBotPluginView;
const byId = (id) => document.getElementById(id);
const source = byId("history-source");
const refresh = byId("history-refresh");
const status = byId("history-status");
const list = byId("history-items");
const audio = byId("history-audio");
const sources = {
  preview: "WebUI 试听",
  command: "聊天命令 /btts",
  tool: "LLM 工具",
};
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "medium",
  timeStyle: "medium",
});
let items = [];
let audioUrl = "";
let playback = 0;

function setStatus(message, error = false) {
  status.textContent = message;
  status.hidden = !message;
  status.dataset.error = String(error);
}

function stopPlayback() {
  playback += 1;
  audio.removeAttribute("src");
  audio.load();
  audio.hidden = true;
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = "";
}

async function play(item, row) {
  stopPlayback();
  const current = playback;
  setStatus("正在加载音频…");
  try {
    const result = await bridge.apiGet("history/audio", { id: item.id });
    if (current !== playback) return;
    const bytes = Uint8Array.from(atob(result.audio), (char) => char.charCodeAt(0));
    audioUrl = URL.createObjectURL(new Blob([bytes], { type: result.mime }));
    row.append(audio);
    audio.src = audioUrl;
    audio.hidden = false;
    setStatus("");
    await audio.play().catch(() => {});
  } catch (error) {
    if (current === playback) setStatus(error.message || "播放失败。", true);
  }
}

function renderItems() {
  stopPlayback();
  const visible = items.filter((item) => !source.value || item.source === source.value);
  const rows = visible.map((item) => {
    const row = document.createElement("li");
    row.className = "history-item";
    const line = document.createElement("div");
    line.className = "history-line";
    const info = document.createElement("div");
    info.className = "history-info";
    const title = document.createElement("strong");
    title.textContent = sources[item.source];
    const detail = document.createElement("small");
    const labels = [dateFormat.format(item.created_at), item.voice_id, item.format.toUpperCase()];
    if (item.parts > 1) labels.push(`第 ${item.part}/${item.parts} 段`);
    detail.textContent = labels.join(" · ");
    info.append(title, detail);
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "播放";
    button.setAttribute("aria-label", `播放${title.textContent} · ${detail.textContent}`);
    button.addEventListener("click", () => play(item, row));
    line.append(info, button);
    row.append(line);
    return row;
  });
  list.replaceChildren(...rows);
  setStatus(rows.length ? "" : "暂无该来源的音频。");
}

async function loadHistory() {
  if (refresh.disabled) return;
  if (!bridge) {
    setStatus("请从 AstrBot 插件详情页打开生成历史。", true);
    return;
  }
  refresh.disabled = true;
  source.disabled = true;
  setStatus("正在读取历史…");
  try {
    await bridge.ready();
    const result = await bridge.apiGet("history");
    items = result.items;
    renderItems();
  } catch (error) {
    setStatus(error.message || "读取历史失败。", true);
  } finally {
    refresh.disabled = false;
    source.disabled = false;
  }
}

export function showHistory(open) {
  if (open) {
    loadHistory();
  } else {
    stopPlayback();
  }
}

refresh.addEventListener("click", loadHistory);
source.addEventListener("change", renderItems);
audio.addEventListener("error", () => {
  if (audioUrl) setStatus("浏览器无法播放这段历史音频。", true);
});
