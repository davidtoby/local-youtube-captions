const byId = (id) => document.getElementById(id);
const version = chrome.runtime?.getManifest?.().version;
if (version) {
  const versionLabel = byId("extension-version");
  versionLabel.textContent = `v${version}`;
  versionLabel.hidden = false;
}
const video = byId("video");
const connection = byId("connection");
const jobCard = byId("job");
const model = byId("model");
const title = byId("job-title");
const elapsed = byId("elapsed");
const phaseTimes = byId("phase-times");
const timingRows = byId("timing-rows");
const runDetails = byId("run-details");
const runDevice = byId("run-device");
const runDeviceLabel = byId("run-device-label");
const runAsr = byId("run-asr");
const runAsrLabel = byId("run-asr-label");
const runEditor = byId("run-editor");
const detail = byId("detail");
const progress = byId("progress");
const error = byId("error");
const actions = byId("actions");
const primary = byId("primary");
const live = byId("live");
const settings = byId("settings");
const target = byId("target");
const targetLabel = byId("target-label");
const capacity = byId("capacity");
const downloaderStatus = byId("downloader-status");
const asr = byId("asr");
const editor = byId("editor");
const autoSave = byId("autosave");
const destination = byId("model-destination");
const saveDefaults = byId("defaults");
const cachedActions = byId("cached-actions");
const exportButton = byId("export");
const regenerate = byId("regenerate");
const settingsNote = byId("settings-note");
const appearancePanel = byId("appearance");
const appearanceMode = byId("appearance-mode");
const saveAppearance = byId("appearance-save");
const resetAppearance = byId("appearance-reset");
const appearanceNote = byId("appearance-note");
const appearanceFields = CaptionAppearance.languages.map((language) => ({
  language,
  row: byId(`${language}-style`),
  scale: byId(`${language}-scale`),
  value: byId(`${language}-scale-value`),
  color: byId(`${language}-color`),
}));

const stages = {
  queued: "字幕任务已排队",
  captions: "正在检查 YouTube 已有字幕",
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
let appearanceBusy = false;
let appearanceMessage = "";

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

async function checkDownloader() {
  const config = configuration;
  const videoId = state?.videoId;
  downloaderStatus.hidden = !config?.connected || !videoId;
  if (downloaderStatus.hidden) return;
  const device = config.targets.find((item) => item.id === config.target)?.label || "所选设备";
  downloaderStatus.textContent = `${device} · 正在检查 yt-dlp 版本…`;
  let text;
  try {
    const status = await request("downloader-status", { tabId: state.tabId, videoId, target: config.target });
    if (status.unreachable) text = "无法读取 yt-dlp 版本，请检查设备的字幕服务。";
    else if (!status.installed) text = "无法读取 yt-dlp 版本，请检查是否已安装。";
    else if (status.updateAvailable) {
      text = `yt-dlp ${status.installed} → ${status.latest} 可更新。请在这台 Mac 上运行 brew upgrade yt-dlp。`;
    } else {
      text = `yt-dlp ${status.installed} · ${status.latest ? "已达到最新稳定版" : "暂时无法查询最新稳定版"}`;
    }
  } catch {
    text = "暂时无法检查 yt-dlp 版本。";
  }
  if (config === configuration) {
    downloaderStatus.textContent = `${device} · ${text}`;
  }
}

function etaLabel(seconds) {
  if (!Number.isFinite(seconds)) return "等待音轨时长，暂时无法估算";
  const rounded = Math.ceil(seconds / 5) * 5;
  const minutes = Math.floor(rounded / 60);
  return minutes ? `预计剩余 ${minutes} 分 ${rounded % 60} 秒` : `预计剩余 ${rounded} 秒`;
}

const timingFields = [
  ["queueMs", "本机排队"],
  ["studioQueueMs", "Mac Studio 排队"],
  ["studioWaitMs", "等待 Studio 任务"],
  ["captionsMs", "检查与读取已有字幕"],
  ["downloadMs", "获取音轨"],
  ["prepareMs", "音频预处理"],
  ["transcribeMs", "转写与词级对齐"],
  ["translateMs", "校准与翻译"],
  ["returnMs", "Studio 回传与校验"],
  ["publishMs", "生成 SRT、缓存与导出"],
  ["coordinationMs", "调度、连接与轮询等开销"],
];

const recordedMs = (value) => Number.isSafeInteger(value) && value >= 0;

function durationLabel(milliseconds) {
  const minutes = Math.floor(milliseconds / 60000);
  const seconds = (milliseconds % 60000 / 1000).toFixed(3).padStart(6, "0");
  return `${minutes} 分 ${seconds} 秒`;
}

function renderTiming(job) {
  const ready = job?.state === "ready";
  elapsed.hidden = phaseTimes.hidden = !ready;
  if (!ready) return;
  const total = recordedMs(job.elapsedMs) ? job.elapsedMs : null;
  const label = job.timingMode === "cache" ? "本次读取耗时"
    : job.timingMode === "resume" ? "本次接续耗时" : "实际总耗时";
  elapsed.textContent = `${label} ${total === null ? "未记录" : durationLabel(total)}`;

  const timings = job.timingBreakdown;
  const measured = timingFields.filter(([key]) => recordedMs(timings?.[key]));
  const hasBreakdown = total !== null && measured.length > 0
    && measured.reduce((sum, [key]) => sum + timings[key], 0) === total;
  const transcribeSkipped = job.transcriptReused ? "复用原声缓存" : nativeSource(job) ? "已跳过" : "";
  const translateSkipped = job.sourceType === "native-bilingual" ? "已跳过" : "";
  let rows;
  if (hasBreakdown) {
    rows = timingFields.flatMap(([key, name]) => {
      if (recordedMs(timings[key])) return [[name, durationLabel(timings[key])]];
      if (key === "transcribeMs") return [[name, transcribeSkipped || "未分项记录"]];
      if (key === "translateMs") return [[name, translateSkipped || "未分项记录"]];
      return [];
    });
  } else {
    const original = job.timingMode !== "cache" && job.timingMode !== "resume";
    const asr = original && !transcribeSkipped && recordedMs(job.transcribeMs) ? job.transcribeMs : null;
    const translation = original && !translateSkipped && recordedMs(job.translateMs) ? job.translateMs : null;
    const measuredTotal = (asr ?? 0) + (translation ?? 0);
    const comparable = total === null || measuredTotal <= total;
    rows = [
      ["转写与词级对齐", transcribeSkipped || (comparable && asr !== null ? durationLabel(asr) : "未分项记录")],
      ["校准与翻译", translateSkipped || (comparable && translation !== null ? durationLabel(translation) : "未分项记录")],
    ];
    if (total !== null) rows.push(["未分项记录", durationLabel(total - (comparable ? measuredTotal : 0))]);
  }
  const content = document.createDocumentFragment();
  for (const [name, value] of rows) {
    const label = document.createElement("dt");
    const duration = document.createElement("dd");
    label.textContent = name;
    duration.textContent = value;
    content.append(label, duration);
  }
  timingRows.replaceChildren(content);
}

function renderAppearance() {
  appearancePanel.hidden = !state?.appearance;
  if (appearancePanel.hidden) return;
  const { mode, profiles } = CaptionAppearance.normalize(state.appearance);
  appearanceMode.value = mode;
  appearanceMode.disabled = saveAppearance.disabled = resetAppearance.disabled = appearanceBusy;
  for (const field of appearanceFields) {
    const profile = profiles[mode][field.language];
    field.row.hidden = mode !== "both" && mode !== field.language;
    field.scale.disabled = field.color.disabled = appearanceBusy;
    if (document.activeElement !== field.scale) field.scale.value = profile.scale;
    field.value.value = `${field.scale.value}%`;
    if (document.activeElement !== field.color) field.color.value = profile.color;
  }
  appearanceNote.textContent = appearanceMessage;
  appearanceNote.hidden = !appearanceMessage;
}

function renderCompletedModels(job) {
  const device = job?.targetLabel;
  const native = nativeSource(job);
  const asr = native || (job?.asr && (configuration?.asrs.find((item) => item.id === job.asr)?.label || job.asr));
  const editor = job?.sourceType === "native-bilingual" ? "直接使用现有字幕" : job?.editorLabel;
  runDetails.hidden = job?.state !== "ready" || ![device, asr, editor].some(Boolean);
  if (!runDetails.hidden) {
    runDeviceLabel.textContent = native ? "处理设备" : "转写设备";
    runAsrLabel.textContent = native ? "字幕来源" : "语音转写";
    runDevice.textContent = device || "未记录";
    runAsr.textContent = asr || "未记录";
    runEditor.textContent = editor || "未记录";
  }
}

function nativeSource(job) {
  return job?.sourceType === "native-bilingual" ? "YouTube 中英字幕"
    : job?.sourceType === "native-partial" ? "YouTube 字幕 · 补译缺失语言"
    : job?.sourceType === "native-single" ? "YouTube 单语字幕" : "";
}

function render() {
  const job = state?.job;
  const available = Boolean(state?.videoId);
  const online = job && job.state !== "offline";
  const ready = job?.state === "ready";
  const working = job?.state === "working";
  const selectedEditor = configuration?.editors.find((item) => item.id === editor.value);
  const failedEditor = job?.regenerationFailure?.editorLabel;
  const regenerationError = job?.regenerationError && (failedEditor
    ? `用 ${failedEditor} 重新生成失败。 ${job.regenerationError}` : job.regenerationError);
  connection.textContent = online ? "本地服务已连接" : job ? "本地服务不可用" : available ? "检查连接" : "YouTube";
  connection.dataset.state = online ? "online" : job ? "offline" : "checking";
  video.textContent = available ? (state.title || "当前 YouTube 视频") : "请打开一个 YouTube 视频观看页。";
  error.textContent = message || regenerationError || "";
  error.hidden = !error.textContent;
  jobCard.hidden = actions.hidden = !available;
  renderTiming(job);
  renderCompletedModels(job);
  renderAppearance();
  progress.hidden = !working;
  cachedActions.hidden = !ready;
  live.hidden = !online || (!state?.liveActive && (working || ready));
  live.disabled = busy;
  live.textContent = state?.liveActive ? "停止实时字幕" : "开启实时字幕";
  primary.disabled = busy || working || (online && !ready && (!asr.value || !editor.value));
  settings.hidden = !available || !configuration || !online;
  target.hidden = targetLabel.hidden = !configuration || configuration.targets.length < 2;
  capacity.hidden = !online || !configuration?.connected || !Number.isInteger(configuration?.maxJobs);
  if (!capacity.hidden) capacity.textContent = `最多并行运行 ${configuration.maxJobs} 个任务，资源不足时自动排队。`;
  target.disabled = busy || working;
  asr.disabled = editor.disabled = autoSave.disabled = saveDefaults.disabled = busy || working || !configuration?.connected;
  exportButton.disabled = busy || !online;
  regenerate.disabled = busy || !online || !asr.value || !editor.value;
  destination.textContent = selectedEditor?.host ? `选择此模型会将字幕文本发送到 ${selectedEditor.host}。` : "";
  destination.hidden = !destination.textContent;
  settingsNote.textContent = preferencesMessage || configuration?.warning || "";
  settingsNote.hidden = !settingsNote.textContent;

  if (!available) return;
  const native = nativeSource(job);
  const idle = job.state === "idle";
  const asrId = idle ? asr.value : job.asr;
  const asrName = native || (asrId && (configuration?.asrs.find((item) => item.id === asrId)?.label || asrId));
  const editorName = job.sourceType === "native-bilingual" ? "直接使用现有字幕"
    : idle ? selectedEditor?.label : job.editorLabel;
  const device = idle ? configuration?.targets.find((item) => item.id === target.value)?.label : job.targetLabel;
  model.textContent = [device, asrName, editorName].filter(Boolean).join("  ·  ");
  model.hidden = ready || !model.textContent;

  if (working) {
    title.textContent = job.stage === "translate" && native ? "正在翻译现有字幕" : stages[job.stage] ?? stages.captions;
    detail.textContent = job.stage === "queued" ? "计算资源空闲后会自动开始。"
      : (Number.isFinite(job.percent) ? `${job.percent}% · ` : "") + etaLabel(job.etaSeconds);
    if (Number.isFinite(job.percent)) progress.value = job.percent;
    else progress.removeAttribute("value");
    primary.textContent = "生成中…";
  } else if (ready) {
    title.textContent = state.visible ? "字幕已开启" : "字幕已隐藏";
    detail.textContent = job.downloadError || (job.download
      ? `已保存到 Downloads · ${job.download}` : "已缓存到本机，下次打开时直接使用。");
    primary.textContent = state.visible ? "隐藏字幕" : "显示字幕";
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
  if (busy || appearanceBusy || refreshRunning) return;
  const id = ++refreshId;
  refreshRunning = true;
  try {
    const current = await request("panel-status", { config: !configuration || state?.job?.state === "offline" });
    if (id !== refreshId) return;
    if (current.config) setConfig(current.config);
    state = current;
    if (current.config) void checkDownloader();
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

async function actAppearance(type, change) {
  if (appearanceBusy || !state?.appearance) return;
  appearanceBusy = true;
  refreshId += 1;
  appearanceMessage = "";
  renderAppearance();
  try {
    const { appearance } = await request(type, { tabId: state.tabId, videoId: state.videoId, change });
    state.appearance = appearance;
    if (type === "appearance-save") appearanceMessage = "当前模式的外观和位置已设为默认。";
  } catch (problem) {
    appearanceMessage = problem.message;
  } finally {
    appearanceBusy = false;
    renderAppearance();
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
    void checkDownloader();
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
appearanceMode.addEventListener("change", () => void actAppearance("appearance-set", { mode: appearanceMode.value }));
for (const field of appearanceFields) {
  field.scale.addEventListener("input", () => { field.value.value = `${field.scale.value}%`; });
  field.scale.addEventListener("change", () => void actAppearance("appearance-set", {
    language: field.language, scale: Number(field.scale.value),
  }));
  field.color.addEventListener("change", () => void actAppearance("appearance-set", {
    language: field.language, color: field.color.value,
  }));
}
saveAppearance.addEventListener("click", () => void actAppearance("appearance-save"));
resetAppearance.addEventListener("click", () => void actAppearance("appearance-reset"));
saveDefaults.addEventListener("click", () => void act("save-defaults"));
regenerate.addEventListener("click", () => void act("generate", true));
exportButton.addEventListener("click", () => void act("export"));
live.addEventListener("click", () => void act("toggle-live"));
void refresh();
setInterval(() => void refresh(), 2000);
