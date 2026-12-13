(() => {
  if (globalThis.localYouTubeCaptions) return;
  globalThis.localYouTubeCaptions = true;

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
    .captions { bottom: 13%; width: max-content; max-width: 84%; line-height: 1.35; }
    .english, .chinese, .status, .delay { background: rgba(12,16,23,.9); }
    .english, .chinese { width: fit-content; margin: 2px auto; padding: .14em .45em; border-radius: 6px; }
    .english { font-size: clamp(14px, 2vw, 28px); }
    .chinese { font-size: clamp(16px, 2.3vw, 32px); color: #ffedb9; font-weight: 600; }
    .delay { display: table; margin: 0 auto 4px; padding: 2px 6px; border-radius: 4px; font-size: 11px; }
    .status { top: 12px; max-width: 82%; width: max-content; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    [hidden] { display: none !important; }
  `;
  const captions = document.createElement("div");
  captions.className = "captions";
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
      batchRequest += 1;
      clearTimeout(batchTimer);
      if (id) void refreshBatch(id);
      recent = status = undefined;
      nextCue = 0;
      host.remove();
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
    const activeStatus = status && (status.sticky || clock < status.until) ? status.message : "";
    if (!cue && !activeStatus) {
      host.remove();
      return;
    }
    if (host.parentElement !== root) root.append(host);
    if (lastDrawn.cue !== cue || lastDrawn.delayed !== delayed) {
      captions.hidden = !cue;
      english.textContent = cue?.en ?? "";
      chinese.textContent = cue?.zh ?? "";
      chinese.hidden = !cue?.zh;
      delay.hidden = !delayed;
    }
    if (lastDrawn.status !== activeStatus) {
      hint.hidden = !activeStatus;
      hint.textContent = activeStatus;
    }
    lastDrawn = { cue, delayed, status: activeStatus };
  }

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (message.to !== "page" || sender.id !== chrome.runtime.id) return;
    syncPlayer();
    if (message.type === "check") {
      reply({ id: videoId, playerReady: Boolean(player), liveActive: Boolean(captureId), duration: player?.duration,
        hasBatch: Boolean(batchCues), visible: batchVisible });
      return;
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
