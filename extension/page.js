(() => {
  if (globalThis.localYouTubeCaptions) return;
  globalThis.localYouTubeCaptions = true;

  const { key: appearanceKey, modes, languages, clamp, normalize } = CaptionAppearance;
  let savedAppearance = normalize();
  let appearance = savedAppearance;
  let appearanceChanged = false;
  let drag;

  let player;
  let handlers;
  let videoId;
  let captureId;
  let liveCues = [];
  let batchCues;
  let batchVisible = true;
  let batchTimer;
  let batchRequest = 0;
  let recent;
  let status;
  let epoch = 0;
  let since = 0;
  let wasPlaying = false;
  let waiting = false;
  let lastMessage = 0;
  let previousTime = -1;
  let nextCue = 0;
  let lastDrawn = {};

  const host = document.createElement("div");
  host.style.cssText = "all:initial;position:absolute;inset:0;z-index:65;pointer-events:none";
  const shadow = host.attachShadow({ mode: "closed" });
  const styles = document.createElement("style");
  styles.textContent = `
    .captions, .status {
      position: absolute; left: 50%; transform: translateX(-50%); color: #fff;
      font-family: -apple-system, BlinkMacSystemFont, sans-serif; text-align: center;
      overflow-wrap: anywhere; user-select: none; white-space: pre-line;
    }
    .captions {
      bottom: 13%; width: max-content; max-width: 84%; line-height: 1.35;
      pointer-events: auto; cursor: grab; touch-action: none;
    }
    .captions[data-dragging] { cursor: grabbing; }
    .english, .chinese, .status, .delay { background: rgba(12,16,23,.9); }
    .english, .chinese { width: fit-content; margin: 2px auto; padding: .14em .45em; border-radius: 6px; }
    .english { font-size: calc(clamp(14px, 2vw, 28px) * var(--en-scale, 1)); color: var(--en-color, #fff); }
    .chinese { font-size: calc(clamp(16px, 2.3vw, 32px) * var(--zh-scale, 1)); color: var(--zh-color, #ffedb9); font-weight: 600; }
    .delay { display: table; margin: 0 auto 4px; padding: 2px 6px; border-radius: 4px; font-size: 11px; }
    .status { top: 12px; max-width: 82%; width: max-content; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    [hidden] { display: none !important; }
  `;
  const captions = document.createElement("div");
  captions.className = "captions";
  captions.title = "拖动字幕调整位置";
  const delay = document.createElement("div");
  delay.className = "delay";
  delay.textContent = "实时转写 · 延迟";
  const english = document.createElement("div");
  english.className = "english";
  const chinese = document.createElement("div");
  chinese.className = "chinese";
  const hint = document.createElement("div");
  hint.className = "status";
  hint.setAttribute("role", "status");
  captions.hidden = hint.hidden = true;
  captions.append(delay, english, chinese);
  shadow.append(styles, captions, hint);

  function applyPosition() {
    const width = host.clientWidth;
    const height = host.clientHeight;
    if (!width || !height || captions.hidden) return;
    const { x, bottom } = appearance.position;
    const minCenter = Math.min(width / 2, captions.offsetWidth / 2 + 4);
    const maxBottom = Math.max(0, height - captions.offsetHeight - 4);
    captions.style.left = `${clamp(width * x / 100, minCenter, width - minCenter)}px`;
    captions.style.bottom = `${clamp(height * bottom / 100, Math.min(4, maxBottom), maxBottom)}px`;
  }

  function applyAppearance(value) {
    appearance = normalize(value);
    const profile = appearance.profiles[appearance.mode];
    for (const language of languages) {
      captions.style.setProperty(`--${language}-scale`, profile[language].scale / 100);
      captions.style.setProperty(`--${language}-color`, profile[language].color);
    }
    render();
    applyPosition();
  }

  function readSavedAppearance(value) {
    savedAppearance = normalize(value);
    if (!appearanceChanged) applyAppearance(savedAppearance);
  }

  const appearanceReady = chrome.storage.local.get(appearanceKey).then(
    (values) => readSavedAppearance(values[appearanceKey]), () => {},
  );
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes[appearanceKey]) readSavedAppearance(changes[appearanceKey].newValue);
  });

  async function updateAppearance(message) {
    await appearanceReady;
    if (!videoId || message.videoId !== videoId) return { error: "当前视频已切换。" };
    if (message.type === "appearance-reset") {
      appearanceChanged = false;
      applyAppearance(savedAppearance);
    } else if (message.type === "appearance-save") {
      const next = normalize(savedAppearance);
      next.mode = appearance.mode;
      next.profiles[next.mode] = appearance.profiles[next.mode];
      next.position = appearance.position;
      await chrome.storage.local.set({ [appearanceKey]: next });
      savedAppearance = next;
    } else {
      const next = normalize(appearance);
      const { mode, language, scale, color } = message.change ?? {};
      if (modes.includes(mode)) next.mode = mode;
      if (languages.includes(language)) {
        const style = next.profiles[next.mode][language];
        if (scale !== undefined) style.scale = scale;
        if (color !== undefined) style.color = color;
      }
      appearanceChanged = true;
      applyAppearance(next);
    }
    return { appearance };
  }

  function finishDrag(event) {
    if (drag?.pointerId !== event.pointerId) return;
    drag = undefined;
    delete captions.dataset.dragging;
    render();
  }

  captions.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || drag || !lastDrawn.cue) return;
    const bounds = captions.getBoundingClientRect();
    drag = {
      pointerId: event.pointerId,
      offsetX: event.clientX - (bounds.left + bounds.width / 2),
      offsetY: event.clientY - bounds.bottom,
      cue: lastDrawn.cue,
      delayed: lastDrawn.delayed,
    };
    captions.dataset.dragging = "";
    captions.setPointerCapture(event.pointerId);
    event.preventDefault();
    event.stopPropagation();
  });
  captions.addEventListener("pointermove", (event) => {
    if (drag?.pointerId !== event.pointerId) return;
    const area = host.getBoundingClientRect();
    if (!area.width || !area.height) return;
    appearanceChanged = true;
    appearance = { ...appearance, position: {
      x: clamp(100 * (event.clientX - drag.offsetX - area.left) / area.width, 0, 100),
      bottom: clamp(100 * (area.bottom - event.clientY + drag.offsetY) / area.height, 0, 100),
    } };
    applyPosition();
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    captions.addEventListener(type, finishDrag);
  }
  captions.addEventListener("click", (event) => event.stopPropagation());
  const resize = new ResizeObserver(applyPosition);
  resize.observe(host);
  resize.observe(captions);

  function syncPlayer() {
    const id = youtubeWatchId(location.href);
    if (id !== videoId) {
      const oldCapture = captureId;
      captureId = undefined;
      if (oldCapture) send("stop", { sessionId: oldCapture });
      videoId = id;
      liveCues = [];
      batchCues = undefined;
      batchVisible = true;
      drag = undefined;
      delete captions.dataset.dragging;
      appearanceChanged = false;
      batchRequest += 1;
      clearTimeout(batchTimer);
      if (id) void refreshBatch(id);
      recent = status = undefined;
      nextCue = 0;
      host.remove();
      applyAppearance(savedAppearance);
    }
    const video = id ? document.querySelector("#movie_player video.html5-main-video") : null;
    if (video === player) return;
    handlers?.abort();
    player = video;
    waiting = false;
    snapshot(true);
    if (!player) return;
    handlers = new AbortController();
    const listen = (event, handler) => player.addEventListener(event, handler, {
      signal: handlers.signal,
    });
    applyAppearance(appearance);
    for (const event of ["playing", "seeked"]) {
      listen(event, () => {
        waiting = false;
        snapshot(true);
      });
    }
    listen("waiting", () => {
      waiting = true;
      snapshot(true);
    });
    for (const event of ["pause", "ended", "seeking", "ratechange", "emptied"]) {
      listen(event, () => snapshot(true));
    }
    listen("timeupdate", render);
  }

  async function refreshBatch(id) {
    const request = ++batchRequest;
    clearTimeout(batchTimer);
    const job = await chrome.runtime.sendMessage({
      to: "worker", type: "batch-status", videoId: id,
    }).catch(() => null);
    if (request !== batchRequest || id !== videoId) return;
    if (job?.state === "ready" && Array.isArray(job.cues)) {
      batchCues = job.cues;
      nextCue = 0;
      recent = status = undefined;
      render();
    } else if (job?.state === "working") {
      batchTimer = setTimeout(() => void refreshBatch(id), 2200);
    }
  }

  function send(type, fields) {
    void chrome.runtime.sendMessage({ to: "offscreen", type, ...fields }).catch(() => {});
  }

  function snapshot(force = false) {
    if (!captureId) return;
    const clock = performance.now();
    const root = player?.closest("#movie_player");
    const playing = Boolean(
      player && player.readyState >= 2 && !player.paused && !player.seeking
      && !player.ended && !waiting && !root?.classList.contains("ad-showing")
      && player.playbackRate > 0
    );
    if (force || playing !== wasPlaying) {
      epoch += 1;
      wasPlaying = playing;
      since = player?.currentTime ?? 0;
      recent = undefined;
      if (status?.sticky && playing) status = undefined;
    } else if (clock - lastMessage < 220) {
      return;
    }
    lastMessage = clock;
    send("playback", {
      sessionId: captureId,
      state: {
        playing, epoch, since, wall: performance.timeOrigin + clock,
        time: player?.currentTime ?? 0, rate: player?.playbackRate ?? 1,
      },
    });
  }

  function showStatus(message, sticky = false) {
    status = { message, sticky, until: performance.now() + 6500 };
    render();
  }

  function render() {
    const root = player?.closest("#movie_player");
    if (!root || root.classList.contains("ad-showing")) {
      host.remove();
      return;
    }
    const clock = performance.now();
    const time = player.currentTime;
    const cues = batchCues ?? liveCues;
    if (time < previousTime) nextCue = 0;
    previousTime = time;
    while (nextCue < cues.length && time >= cues[nextCue].end) nextCue += 1;
    const visible = !batchCues || batchVisible;
    let cue = visible && !player.seeking && cues[nextCue]?.start <= time ? cues[nextCue] : null;
    let delayed = false;
    if (!batchCues && !cue && recent && captureId && wasPlaying && !player.paused && !player.seeking) {
      const first = recent.cues[0].start;
      const displayTime = first + (clock - recent.received) / 1000 * player.playbackRate;
      cue = recent.cues.find((item) => displayTime >= item.start && displayTime < item.end);
      delayed = Boolean(cue);
    }
    if (drag && visible) ({ cue, delayed } = drag);
    const activeStatus = status && (status.sticky || clock < status.until) ? status.message : "";
    if (!cue && !activeStatus) {
      host.remove();
      return;
    }
    if (host.parentElement !== root) root.append(host);
    const mode = appearance.mode;
    if (lastDrawn.cue !== cue || lastDrawn.delayed !== delayed || lastDrawn.mode !== mode) {
      english.textContent = cue?.en ?? "";
      chinese.textContent = cue?.zh ?? "";
      english.hidden = mode === "zh" || !cue?.en;
      chinese.hidden = mode === "en" || !cue?.zh;
      captions.hidden = english.hidden && chinese.hidden;
      delay.hidden = !delayed;
      applyPosition();
    }
    if (lastDrawn.status !== activeStatus) {
      hint.hidden = !activeStatus;
      hint.textContent = activeStatus;
    }
    lastDrawn = { cue, delayed, mode, status: activeStatus };
  }

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (message.to !== "page" || sender.id !== chrome.runtime.id) return;
    syncPlayer();
    if (message.type === "check") {
      appearanceReady.then(() => reply({ id: videoId, playerReady: Boolean(player),
        liveActive: Boolean(captureId), duration: player?.duration, hasBatch: Boolean(batchCues),
        visible: batchVisible, appearance }));
      return true;
    }
    if (["appearance-set", "appearance-save", "appearance-reset"].includes(message.type)) {
      updateAppearance(message).then(reply, (error) => reply({ error: error.message }));
      return true;
    }
    if (message.type === "watch-batch" && message.videoId === videoId) {
      void refreshBatch(videoId);
      return;
    }
    if (message.type === "toggle-batch" && message.videoId === videoId) {
      batchVisible = !batchVisible;
      if (batchVisible && !batchCues) void refreshBatch(videoId);
      render();
      reply({ visible: batchVisible });
      return;
    }
    if (message.type === "start") {
      if (!player || message.videoId !== videoId) {
        reply({ ok: false });
        return;
      }
      captureId = message.sessionId;
      snapshot(true);
      if (wasPlaying) showStatus("正在听取当前视频的声音，字幕将分段出现。");
      else showStatus("本地字幕已开启，请播放视频。", true);
      reply({ ok: true });
      return;
    }
    if (message.type === "error") {
      showStatus(message.message);
      return;
    }
    if (message.sessionId !== captureId) return;
    if (message.type === "ended") {
      captureId = recent = undefined;
      showStatus(message.message || "采集已停止。回看可同步显示已生成的字幕。");
    }
    if (message.type === "notice") showStatus(message.message);
    if (message.type === "cues") {
      liveCues = liveCues.filter((cue) => (cue.start + cue.end) / 2 < message.start ||
        (cue.start + cue.end) / 2 >= message.end);
      liveCues.push(...message.cues);
      liveCues.sort((a, b) => a.start - b.start);
      nextCue = 0;
      if (epoch === message.epoch) {
        recent = { cues: message.cues, received: performance.now() };
      }
      if (status?.message.startsWith("正在听取")) status = undefined;
      render();
    }
  });

  document.addEventListener("yt-navigate-finish", syncPlayer);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && videoId && !batchCues) void refreshBatch(videoId);
  });
  setInterval(() => {
    syncPlayer();
    snapshot();
    render();
  }, 150);
  syncPlayer();
})();
