const byId = (id) => document.getElementById(id);
const video = byId("video");
const connection = byId("connection");
const jobCard = byId("job");
const model = byId("model");
const title = byId("job-title");
const elapsed = byId("elapsed");
const detail = byId("detail");
const progress = byId("progress");
const error = byId("error");
const actions = byId("actions");
const primary = byId("primary");
const live = byId("live");
const settings = byId("settings");
const target = byId("target");
const targetLabel = byId("target-label");
const asr = byId("asr");
const editor = byId("editor");
const autoSave = byId("autosave");
const destination = byId("model-destination");
const saveDefaults = byId("defaults");
const cachedActions = byId("cached-actions");
const exportButton = byId("export");
const regenerate = byId("regenerate");
const settingsNote = byId("settings-note");

const stages = {
  download: "正在获取音轨",
  prepare: "正在整理音频时间轴",
  transcribe: "正在转写并对齐时间轴",
  translate: "正在校准原文和翻译",
  save: "正在保存字幕",
};

let state;
let configuration;
let busy = false;
let refreshId = 0;
let refreshRunning = false;
let message = "";
let preferencesMessage = "";

async function request(type, fields = {}) {
  const response = await chrome.runtime.sendMessage({ to: "worker", type, ...fields });
  if (!response) throw new Error("扩展暂时无法连接。请关闭面板后重新打开。");
  if (response.error) throw new Error(response.error);
  return response;
}

function populate(select, choices, chosen) {
  select.replaceChildren(...choices.map(({ id, label, available }) => {
    const option = new Option(available === false ? label + "（未就绪）" : label, id);
    option.disabled = available === false;
    return option;
  }));
  select.value = chosen;
}

function setConfig(config) {
  configuration = config;
  populate(target, config.targets, config.target);
  const enabled = config.asrs.filter((item) => item.available);
  const defaultAsr = enabled.find((item) => item.id === config.defaults.asr)?.id ?? enabled[0]?.id ?? "";
  populate(asr, config.asrs, defaultAsr);
  populate(editor, config.editors, config.defaults.editor);
  autoSave.checked = config.defaults.autoSave;
}

function etaLabel(seconds) {
  if (!Number.isFinite(seconds)) return "等待音轨时长，暂时无法估算";
  const rounded = Math.ceil(seconds / 5) * 5;
  const minutes = Math.floor(rounded / 60);
  return minutes ? `预计剩余 ${minutes} 分 ${rounded % 60} 秒` : `预计剩余 ${rounded} 秒`;
}

function elapsedLabel(job) {
  if (!Number.isFinite(job?.elapsedMs) || job.elapsedMs < 0) return "";
  const seconds = Math.floor(job.elapsedMs / 1000);
  const duration = seconds > 0
    ? `${Math.floor(seconds / 60)} 分 ${String(seconds % 60).padStart(2, "0")} 秒`
    : "少于 1 秒";
  const label = job.timingMode === "cache" ? "本次读取耗时"
    : job.timingMode === "resume" ? "接续处理耗时" : "实际耗时";
  return `${label} ${duration}`;
}

function render() {
  const job = state?.job;
  const available = Boolean(state?.videoId);
  const online = job && job.state !== "offline";
  const ready = job?.state === "ready";
  const working = job?.state === "working";
  const selectedEditor = configuration?.editors.find((item) => item.id === editor.value);
  connection.textContent = online ? "本地服务已连接" : job ? "本地服务不可用" : available ? "检查连接" : "YouTube";
  connection.dataset.state = online ? "online" : job ? "offline" : "checking";
  video.textContent = available ? (state.title || "当前 YouTube 视频") : "请打开一个 YouTube 视频观看页。";
  error.textContent = message || job?.regenerationError || "";
  error.hidden = !error.textContent;
  jobCard.hidden = actions.hidden = !available;
  elapsed.textContent = ready ? elapsedLabel(job) : "";
  elapsed.hidden = !elapsed.textContent;
  progress.hidden = !working;
  cachedActions.hidden = !ready;
  live.hidden = !online || (!state?.liveActive && (working || ready));
  live.disabled = busy;
  live.textContent = state?.liveActive ? "停止实时字幕" : "开启实时字幕";
  primary.disabled = busy || working || (online && !ready && (!asr.value || !editor.value));
  settings.hidden = !available || !configuration || !online;
  target.hidden = targetLabel.hidden = !configuration || configuration.targets.length < 2;
  target.disabled = busy || working;
  asr.disabled = editor.disabled = autoSave.disabled = saveDefaults.disabled = busy || working || !configuration?.connected;
  exportButton.disabled = busy || !online;
  regenerate.disabled = busy || !online || !asr.value || !editor.value;
  destination.textContent = selectedEditor?.host ? `选择此模型会将字幕文本发送到 ${selectedEditor.host}。` : "";
  destination.hidden = !destination.textContent;
  settingsNote.textContent = preferencesMessage || configuration?.warning || "";
  settingsNote.hidden = !settingsNote.textContent;

  if (!available) return;
  const asrName = configuration?.asrs.find((item) => item.id === (job.asr || asr.value))?.label;
  const editorName = job.editorLabel || selectedEditor?.label;
  const device = job.targetLabel || (ready ? "本机" : configuration?.targets.find((item) => item.id === target.value)?.label);
  model.textContent = [device, asrName, editorName].filter(Boolean).join("  ·  ");
  model.hidden = !model.textContent;

  if (working) {
    title.textContent = stages[job.stage] ?? stages.download;
    detail.textContent = (Number.isFinite(job.percent) ? `${job.percent}% · ` : "") + etaLabel(job.etaSeconds);
    if (Number.isFinite(job.percent)) progress.value = job.percent;
    else progress.removeAttribute("value");
    primary.textContent = "生成中…";
  } else if (ready) {
    title.textContent = state.visible ? "双语字幕已开启" : "双语字幕已隐藏";
    detail.textContent = job.downloadError || (job.download
      ? `已保存到 Downloads · ${job.download}` : "已缓存到本机，下次打开时直接使用。");
    primary.textContent = state.visible ? "隐藏双语字幕" : "显示双语字幕";
  } else if (job.state === "offline") {
    title.textContent = "需要启动本地服务";
    detail.textContent = job.error;
    primary.textContent = "重新连接";
  } else if (job.state === "failed") {
    title.textContent = "生成失败";
    detail.textContent = job.error;
    primary.textContent = "重新生成";
  } else {
    title.textContent = "生成中英双语字幕";
    detail.textContent = "字幕生成期间可以关闭面板。";
    primary.textContent = "生成双语字幕";
  }
}

async function refresh() {
  if (busy || refreshRunning) return;
  const id = ++refreshId;
  refreshRunning = true;
  try {
    const current = await request("panel-status", { config: !configuration || state?.job?.state === "offline" });
    if (id !== refreshId) return;
    if (current.config) setConfig(current.config);
    state = current;
    render();
  } catch (problem) {
    if (id === refreshId) {
      message = problem.message;
      render();
    }
  } finally {
    refreshRunning = false;
  }
}

async function act(type, replace = false) {
  if (busy || !state?.videoId) return;
  busy = true;
  refreshId += 1;
  message = preferencesMessage = "";
  render();
  try {
    const options = { target: target.value, asr: asr.value, editor: editor.value,
      autoSave: autoSave.checked, replace };
    const response = await request(type, { tabId: state.tabId, videoId: state.videoId, options });
    if (response.job) state.job = response.job;
    if (type === "toggle-batch") state.visible = response.visible;
    if (type === "save-defaults") preferencesMessage = "已保存为默认设置。";
  } catch (problem) {
    message = problem.message;
  } finally {
    busy = false;
    render();
    void refresh();
  }
}

primary.addEventListener("click", () => {
  if (state.job.state === "offline") {
    message = "";
    void refresh();
  } else if (state.job.state === "ready") {
    void act("toggle-batch");
  } else {
    void act("generate");
  }
});
target.addEventListener("change", async () => {
  if (busy || !state?.videoId) return;
  busy = true;
  refreshId += 1;
  message = preferencesMessage = "";
  render();
  try {
    const { config } = await request("target-config", {
      tabId: state.tabId, videoId: state.videoId, target: target.value,
    });
    setConfig(config);
  } catch (problem) {
    message = problem.message;
    setConfig(configuration);
  } finally {
    busy = false;
    render();
  }
});
asr.addEventListener("change", render);
editor.addEventListener("change", render);
saveDefaults.addEventListener("click", () => void act("save-defaults"));
regenerate.addEventListener("click", () => void act("generate", true));
exportButton.addEventListener("click", () => void act("export"));
live.addEventListener("click", () => void act("toggle-live"));
void refresh();
setInterval(() => void refresh(), 2000);
