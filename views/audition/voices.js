const languageNames = new Intl.DisplayNames(["zh-CN"], { type: "language" });

function languageName(code) {
  return /^[a-z]{2}$/i.test(code || "") ? languageNames.of(code) : code;
}

export function voiceDetail(voice) {
  return [languageName(voice.language_code), voice.accent, voice.voice_id].filter(Boolean).join(" · ");
}

export function notice(element, message = "", error = false) {
  element.textContent = message;
  element.hidden = !message;
  element.dataset.error = String(error);
}

export function createVoiceLibrary(root, bridge, onSelect, remember) {
  const template = document.getElementById("voice-catalog");
  root.append(template.content.cloneNode(true));
  const form = root.querySelector("form");
  const search = form.querySelector("input");
  const language = form.querySelector("select");
  const submit = form.querySelector("button");
  const status = root.querySelector(".catalog-status");
  const list = root.querySelector(".voices");
  const more = root.querySelector(".load-more");
  let enabled = false;
  let selected = "";
  let matches = [];
  let next = null;
  let sequence = 0;
  let timer;

  function render() {
    list.replaceChildren(...matches.map(voice => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "voice";
      button.dataset.voiceId = voice.voice_id;
      const icon = document.createElement("span");
      icon.className = "voice-icon";
      icon.setAttribute("aria-hidden", "true");
      const info = document.createElement("span");
      info.className = "voice-info";
      const name = document.createElement("strong");
      name.textContent = voice.name || "未命名音色";
      const detail = document.createElement("small");
      detail.textContent = voiceDetail(voice);
      info.append(name, detail);
      const indicator = document.createElement("span");
      indicator.className = "voice-indicator";
      indicator.setAttribute("aria-hidden", "true");
      button.append(icon, info, indicator);
      button.setAttribute("aria-pressed", String(voice.voice_id === selected));
      button.addEventListener("click", () => onSelect(voice));
      item.append(button);
      return item;
    }));
  }

  async function load(append = false) {
    if (!enabled || (append && !next)) return;
    clearTimeout(timer);
    const serial = ++sequence;
    const query = append ? next : { search: search.value.trim(), language_code: language.value, page: 1 };
    more.disabled = true;
    list.setAttribute("aria-busy", "true");
    if (!append) {
      next = null;
      more.hidden = true;
      list.replaceChildren();
    }
    notice(status, append ? "正在加载更多音色…" : "正在搜索音色…");
    try {
      const result = await bridge.apiGet("voices", query);
      if (serial !== sequence) return;
      const all = append ? [...matches, ...result.voices] : result.voices;
      matches = [...new Map(all.map(voice => [voice.voice_id, voice])).values()];
      remember(matches);
      next = result.has_more
        ? { ...query, page: query.page + 1, token: result.next_page_token || "" }
        : null;
      render();
      notice(status, matches.length ? "" : "未找到匹配音色。");
    } catch (error) {
      if (serial === sequence) notice(status, error.message || "获取音色失败。", true);
    } finally {
      if (serial === sequence) {
        list.setAttribute("aria-busy", "false");
        more.hidden = !next;
        more.disabled = !next;
      }
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    load();
  });
  search.addEventListener("input", event => {
    if (event.isComposing) return;
    clearTimeout(timer);
    sequence += 1;
    next = null;
    more.hidden = true;
    timer = setTimeout(load, 320);
  });
  language.addEventListener("change", () => load());
  more.addEventListener("click", () => load(true));

  return {
    load,
    setEnabled(value) {
      enabled = value;
      search.disabled = language.disabled = submit.disabled = !value;
      if (!enabled) {
        clearTimeout(timer);
        sequence += 1;
        matches = [];
        next = null;
        list.setAttribute("aria-busy", "false");
        list.replaceChildren();
        more.hidden = true;
        notice(status, "配置 API Key 后可搜索音色。");
      }
    },
    setLanguages(codes) {
      const options = codes.map(code => new Option(languageName(code), code));
      options.sort((a, b) => a.text.localeCompare(b.text, "zh-CN"));
      language.replaceChildren(new Option("全部语言", ""), ...options);
    },
    select(voiceId) {
      selected = voiceId;
      for (const button of list.querySelectorAll(".voice")) {
        button.setAttribute("aria-pressed", String(button.dataset.voiceId === voiceId));
      }
    },
  };
}
