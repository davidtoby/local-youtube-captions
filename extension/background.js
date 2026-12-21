importScripts("youtube.js");

const service = "http://127.0.0.1:8769";
const popupUrl = chrome.runtime.getURL("popup.html");
const recorderUrl = chrome.runtime.getURL("offscreen.html");
let switching = false;

const offscreen = (type, fields = {}) =>
  chrome.runtime.sendMessage({ to: "offscreen", type, ...fields });

function notify(tabId, type, fields = {}) {
  return chrome.tabs.sendMessage(tabId, { to: "page", type, ...fields }).catch(() => {});
}

async function badge(tabId, text) {
  await chrome.action.setBadgeText({ tabId, text }).catch(() => {});
}

async function hasRecorder() {
  const contexts = await chrome.runtime.getContexts({
    contextTypes: ["OFFSCREEN_DOCUMENT"],
    documentUrls: [recorderUrl],
  });
  return contexts.length > 0;
}

async function pageState(tabId) {
  const current = await notify(tabId, "check");
  if (current) return current;
  await chrome.scripting.executeScript({ target: { tabId }, files: ["youtube.js", "appearance.js", "page.js"] });
  return notify(tabId, "check");
}

async function liveToggle(tabId, videoId) {
  if (switching) return;
  switching = true;
  try {
    const recorder = await hasRecorder();
    const current = recorder ? await offscreen("current") : null;
    if (current?.tabId === tabId) {
      await offscreen("stop", { sessionId: current.sessionId });
      return;
    }
    const video = await pageState(tabId);
    if (video?.id !== videoId || !video.playerReady) {
      throw new Error("播放器还没准备好。请先播放视频，再开启实时字幕。");
    }
    const health = await localRequest("/health");
    if (health.service !== "local-youtube-captions") {
      throw new Error("本地端口 8769 未连接到字幕服务。请运行 start.command。");
    }
    if (current?.sessionId) {
      await offscreen("stop", { sessionId: current.sessionId });
    } else if (!recorder) {
      await chrome.offscreen.createDocument({
        url: "offscreen.html",
        reasons: ["USER_MEDIA", "AUDIO_PLAYBACK"],
        justification: "Capture audio from a YouTube tab the user selects and keep its audio audible.",
      });
    }
    const sessionId = crypto.randomUUID();
    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
    const started = await offscreen("start", { streamId, tabId, sessionId });
    if (!started?.ok) throw new Error(started?.error || "无法采集标签页声音。");
    const page = await notify(tabId, "start", { sessionId, videoId });
    if (!page?.ok) {
      await offscreen("stop", { sessionId });
      throw new Error("视频已切换。请对当前视频重新开启实时字幕。");
    }
    await chrome.action.setBadgeBackgroundColor({ tabId, color: "#167253" });
    await badge(tabId, "ON");
  } finally {
    switching = false;
  }
}

async function localRequest(path, method = "GET", data, timeout = 6500) {
  let response;
  try {
    const headers = { "X-Local-Captions": "1" };
    if (data) headers["Content-Type"] = "application/json";
    response = await fetch(service + path, { method, headers,
      body: data ? JSON.stringify(data) : undefined, signal: AbortSignal.timeout(timeout) });
  } catch {
    throw new Error("请运行 start.command 启动本地字幕服务。");
  }
  if (response.status === 404) {
    throw new Error("请重启 start.command，加载新版字幕服务。");
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || "本地字幕服务返回了错误。");
  return result;
}

async function panel(message) {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const videoId = youtubeWatchId(tab?.url);
  if (!videoId) return { videoId: null };
  const tabId = tab.id;
  const path = `/batch/${videoId}`;
  const title = tab.title?.replace(/^\(\d+\)\s+|\s+- YouTube$/g, "");
  if (message.type !== "panel-status" &&
      (message.tabId !== tabId || message.videoId !== videoId)) {
    throw new Error("当前视频已切换。请重新打开控制面板。");
  }
  if (message.type === "target-config") {
    return { config: await localRequest("/config?" + new URLSearchParams({ target: message.target })) };
  }
  if (message.type === "downloader-status") {
    return localRequest("/downloader?" + new URLSearchParams({ target: message.target }), "GET", undefined, 10000);
  }

  const page = await pageState(tabId);
  if (["appearance-set", "appearance-save", "appearance-reset"].includes(message.type)) {
    const result = await notify(tabId, message.type, { videoId, change: message.change });
    if (!result) throw new Error("请刷新 YouTube 后再调整字幕外观。");
    return result;
  }
  if (message.type === "save-defaults") {
    return localRequest("/config", "POST", message.options);
  }
  if (message.type === "export") {
    return { job: await localRequest(path + "/export", "POST", { title }) };
  }
  if (message.type === "generate") {
    const job = await localRequest(path, "POST", { ...message.options, title, duration: page?.duration });
    if (page?.liveActive && await hasRecorder()) {
      await offscreen("stopTab", { tabId }).catch(() => {});
    }
    void notify(tabId, "watch-batch", { videoId });
    return { job };
  }
  if (message.type === "toggle-batch") {
    const state = await notify(tabId, "toggle-batch", { videoId });
    if (!state) throw new Error("播放器还没准备好。请刷新 YouTube 后再试。");
    return state;
  }
  if (message.type === "toggle-live") {
    await liveToggle(tabId, videoId);
    return { ok: true };
  }

  let job;
  let config;
  try {
    [job, config] = await Promise.all([localRequest(path), message.config ? localRequest("/config") : null]);
  } catch (error) {
    job = { state: "offline", error: error.message };
  }
  if (job.state === "ready" && !page?.hasBatch) {
    void notify(tabId, "watch-batch", { videoId });
  }
  return {
    videoId, tabId, title, job, config, appearance: page?.appearance,
    liveActive: Boolean(page?.liveActive), visible: page?.visible !== false,
  };
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message.to !== "worker" || sender.id !== chrome.runtime.id) return;
  if (sender.url === recorderUrl) {
    if (message.type === "ended") void badge(message.tabId, "");
    void notify(message.tabId, message.type, message.fields);
    return;
  }
  if (sender.url === popupUrl) {
    panel(message).then(reply, error => reply({ error: error.message }));
    return true;
  }
  if (message.type === "batch-status" && sender.frameId === 0 && sender.tab?.id != null) {
    (async () => {
      const tab = await chrome.tabs.get(sender.tab.id);
      const videoId = youtubeWatchId(tab.url);
      if (!videoId || message.videoId !== videoId) return { state: "idle" };
      return localRequest(`/batch/${videoId}?cues=1`);
    })().then(reply, error => reply({ state: "offline", error: error.message }));
    return true;
  }
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  if (await hasRecorder()) await offscreen("stopTab", { tabId }).catch(() => {});
});
