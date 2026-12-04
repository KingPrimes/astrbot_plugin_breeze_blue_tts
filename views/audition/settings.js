import { notice } from "./voices.js";

const byId = id => document.getElementById(id);
const readPath = (source, path) => path.reduce((value, key) => value?.[key], source);

export function createSettings(bridge, openPicker, voiceLabel, onSaved) {
  const form = byId("settings-form");
  const groups = byId("settings-fields");
  const navigation = byId("settings-nav");
  const status = byId("settings-status");
  const reload = byId("settings-reload");
  const save = byId("settings-save");
  const reset = byId("settings-reset");
  const retry = byId("settings-retry");
  const bindings = new Map();
  let state;
  let busy = false;
  let saved = false;

  function changes() {
    const patch = {};
    for (const { path, read } of bindings.values()) {
      const value = read();
      if (value === undefined || JSON.stringify(value) === JSON.stringify(readPath(state.values, path))) continue;
      if (path.length === 1) patch[path[0]] = value;
      else (patch[path[0]] ??= {})[path[1]] = value;
    }
    return patch;
  }

  function refresh() {
    const dirty = state && Object.keys(changes()).length > 0;
    save.disabled = reset.disabled = busy || !dirty;
    const feedback = state?.reload_required ? "部分设置待重载" : "已保存";
    byId("settings-dirty").textContent = dirty ? "有未保存的修改" : (saved ? feedback : "");
  }

  function addControl(container, path, field) {
    const id = `setting-${path.join("-")}`;
    const name = path.at(-1);
    const row = document.createElement("div");
    row.className = "setting-row";
    const label = document.createElement("label");
    label.textContent = name === "voice_id" ? "全局默认音色" : field.description;
    label.htmlFor = id;
    const help = document.createElement("small");
    help.id = `${id}-help`;
    help.className = "muted";
    help.textContent = name === "voice_id" ? "会话音色优先。" : (field.hint || "");
    const copy = document.createElement("div");
    copy.className = "setting-copy";
    copy.append(label);
    if (field.hint) copy.append(help);
    const control = document.createElement("div");
    control.className = "setting-control";
    let read, write;

    if (name === "voice_id") {
      let current = "";
      const value = document.createElement("strong");
      value.className = "setting-voice-value";
      const choose = document.createElement("button");
      choose.type = "button";
      choose.id = id;
      choose.textContent = "从音色库选择";
      choose.addEventListener("click", () => openPicker(current, voice => {
        write(voice.voice_id);
        refresh();
      }));
      const clear = document.createElement("button");
      clear.type = "button";
      clear.textContent = "清除";
      clear.addEventListener("click", () => {
        write("");
        refresh();
      });
      control.append(value, choose, clear);
      control.classList.add("voice-setting");
      read = () => current;
      write = voice => {
        current = voice || "";
        value.textContent = voiceLabel(current) || "未设置";
        clear.disabled = !current;
      };
    } else if (field.type === "list") {
      label.htmlFor = "";
      label.id = `${id}-label`;
      control.setAttribute("role", "group");
      control.setAttribute("aria-labelledby", label.id);
      control.classList.add("check-options");
      const inputs = field.options.map((option, index) => {
        const item = document.createElement("label");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.value = option;
        item.append(box, field.labels?.[index] || option);
        control.append(item);
        return box;
      });
      read = () => inputs.filter(input => input.checked).map(input => input.value);
      write = options => inputs.forEach(input => { input.checked = options.includes(input.value); });
    } else {
      const element = document.createElement(field.options ? "select" : field.type === "text" ? "textarea" : "input");
      element.id = id;
      if (field.hint) element.setAttribute("aria-describedby", help.id);
      control.append(element);
      read = () => element.value.trim();
      write = value => { element.value = value; };

      if (field.secret) {
        element.type = "password";
        element.autocomplete = "new-password";
        const remove = document.createElement("input");
        remove.type = "checkbox";
        const removeLabel = document.createElement("label");
        removeLabel.className = "remove-key";
        removeLabel.append(remove, "移除已保存的密钥");
        control.append(removeLabel);
        remove.addEventListener("change", () => { element.disabled = remove.checked; });
        read = () => remove.checked ? "" : (element.value.trim() || undefined);
        write = () => {
          element.value = "";
          element.disabled = remove.checked = false;
          element.placeholder = state.api_key_saved ? "已保存，输入新密钥可替换" : "输入 API Key";
          removeLabel.hidden = !state.api_key_saved;
        };
      } else if (field.options) {
        element.append(...field.options.map((option, index) => new Option(field.labels?.[index] || option, option)));
      } else if (field.type === "bool") {
        element.type = "checkbox";
        element.className = "switch";
        element.setAttribute("role", "switch");
        read = () => element.checked;
        write = value => { element.checked = !!value; };
      } else if (field.type === "int" || field.type === "float") {
        const { min, max, step } = field.slider;
        element.type = "number";
        element.required = true;
        Object.assign(element, { min, max, step: field.type === "int" ? 1 : "any" });
        read = () => element.valueAsNumber;
        if (field.type === "float") {
          const slider = document.createElement("input");
          slider.type = "range";
          Object.assign(slider, { min, max, step });
          slider.setAttribute("aria-label", field.description);
          control.classList.add("slider-control");
          control.prepend(slider);
          slider.addEventListener("input", () => { element.value = slider.value; });
          element.addEventListener("input", () => { slider.value = element.value; });
          write = value => { slider.value = element.value = value; };
        }
      } else if (field.type === "text") {
        element.rows = 3;
      }
    }
    bindings.set(path.join("."), { path, read, write });
    row.append(copy, control);
    container.append(row);
  }

  function addGroup(name, title, fields, nested) {
    const section = document.createElement("section");
    section.id = `settings-${name}`;
    section.className = "settings-group";
    const heading = document.createElement("h3");
    heading.textContent = title;
    section.append(heading);
    for (const [key, field] of Object.entries(fields)) {
      addControl(section, nested ? [name, key] : [key], field);
    }
    const link = document.createElement("button");
    link.type = "button";
    link.textContent = title;
    link.addEventListener("click", () => section.scrollIntoView({ block: "start" }));
    navigation.append(link);
    groups.append(section);
  }

  function populate() {
    for (const { path, write } of bindings.values()) write(readPath(state.values, path));
    reload.hidden = !state.reload_required;
    refresh();
  }

  async function load() {
    if (state || busy) return;
    busy = true;
    retry.hidden = true;
    notice(status, "正在读取设置…");
    try {
      if (!bridge) throw new Error("请从 AstrBot 插件详情页打开设置。");
      await bridge.ready();
      const result = await bridge.apiGet("settings");
      const schema = result.schema;
      const basic = ["api_key", "voice_id", "model_id", "language_code", "instructions"];
      const permissions = ["command_admin_only", "tool_admin_only", "group_voice_admin_only"];
      addGroup("basic", "服务与默认音色", Object.fromEntries(basic.map(key => [key, schema[key]])));
      for (const [key, field] of Object.entries(schema)) {
        if (field.type === "object") addGroup(key, field.description, field.items, true);
      }
      addGroup("permissions", "权限", Object.fromEntries(permissions.map(key => [key, schema[key]])));
      state = result;
      form.hidden = false;
      populate();
      notice(status);
    } catch (error) {
      groups.replaceChildren();
      navigation.replaceChildren();
      bindings.clear();
      state = undefined;
      retry.hidden = false;
      notice(status, error.message || "无法读取设置。", true);
    } finally {
      busy = false;
      refresh();
    }
  }

  form.addEventListener("input", refresh);
  form.addEventListener("change", refresh);
  retry.addEventListener("click", load);
  reset.addEventListener("click", () => {
    populate();
    notice(status);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || !state || save.disabled) return;
    const patch = changes();
    busy = true;
    form.inert = true;
    refresh();
    notice(status, "正在保存设置…");
    try {
      const result = await bridge.apiPost("settings/save", patch);
      state = result;
      saved = true;
      populate();
      onSaved(result, "api_key" in patch);
      notice(status, result.reload_required ? "设置已保存，部分选项需要重载插件。" : "设置已保存。");
    } catch (error) {
      notice(status, error.message || "保存设置失败。", true);
    } finally {
      busy = false;
      form.inert = false;
      refresh();
    }
  });

  return {
    load,
    syncVoice(voiceId) {
      if (!state) return;
      const field = bindings.get("voice_id");
      const untouched = field.read() === state.values.voice_id;
      state.values.voice_id = voiceId;
      if (untouched) field.write(voiceId);
      refresh();
    },
  };
}
