const service = "http://127.0.0.1:8769";
let recording;

function report(session, type, fields = {}) {
  void chrome.runtime.sendMessage({
    to: "worker", type, tabId: session.tabId,
    fields: { sessionId: session.sessionId, ...fields },
  }).catch(() => {});
}

function takeBlock(session) {
  const block = session.block;
  session.block = null;
  return block;
}

function finishBlock(session) {
  const block = takeBlock(session);
  if (block?.length >= session.audio.sampleRate * 0.6 && block.audible) {
    session.queue.push(block);
    if (session.queue.length > 3) session.queue.shift();
    void drain(session);
  }
}

async function drain(session) {
  if (session.busy) return;
  session.busy = true;
  try {
    while (recording === session && session.queue.length) {
      const block = session.queue.shift();
      const response = await fetch(`${service}/caption?rate=${session.audio.sampleRate}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: new Blob(block.frames),
        signal: AbortSignal.any([session.abort.signal, AbortSignal.timeout(30000)]),
      });
      if (response.status === 503) {
        report(session, "notice", { message: "上一段音频仍在处理中，继续播放即可。" });
        continue;
      }
      if (!response.ok) throw new Error((await response.json()).error);
      const { cues } = await response.json();
      if (recording !== session || !cues.length) continue;
      report(session, "cues", {
        epoch: block.epoch,
        start: block.start,
        end: block.start + block.length / session.audio.sampleRate * block.rate,
        cues: cues.map((cue) => ({
          en: cue.en, zh: cue.zh,
          start: block.start + cue.start * block.rate,
          end: block.start + cue.end * block.rate,
        })),
      });
    }
  } catch (error) {
    if (recording === session) {
      await stop(session, {
        message: error instanceof TypeError
          ? "本地字幕服务已断开。请重启 start.command 后再试。"
          : error.message || "处理音频超时。请查看终端窗口。",
      });
    }
  } finally {
    session.busy = false;
  }
}

function collect(session, { pcm, rms, end }) {
  const state = session.playback;
  if (recording !== session || !state?.playing) return;
  const now = performance.timeOrigin + performance.now();
  if (now - state.wall > 1800) {
    finishBlock(session);
    return;
  }
  const sampleRate = session.audio.sampleRate;
  const duration = pcm.length / sampleRate;
  const frameWall = now - (session.audio.currentTime - end + duration) * 1000;
  const mediaStart = state.time + (frameWall - state.wall) / 1000 * state.rate;
  if (mediaStart < state.since - 0.08) return;
  let block = session.block;
  if (!block) {
    block = session.block = {
      frames: [], length: 0, audible: false, start: Math.max(state.since, mediaStart),
      epoch: state.epoch, rate: state.rate,
    };
  }
  block.frames.push(pcm);
  block.length += pcm.length;
  block.audible ||= rms >= 0.003;
  const seconds = block.length / sampleRate;
  if (seconds >= 6 || (seconds >= 4 && rms < 0.009)) finishBlock(session);
}

async function stop(session, fields = {}) {
  if (recording !== session) return;
  recording = undefined;
  clearInterval(session.watchdog);
  session.abort.abort();
  session.stream.getTracks().forEach((track) => track.stop());
  await session.audio.close().catch(() => {});
  report(session, "ended", fields);
}

async function start({ streamId, tabId, sessionId }) {
  let stream;
  let audio;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: streamId } },
      video: false,
    });
    audio = new AudioContext();
    const source = audio.createMediaStreamSource(stream);
    source.connect(audio.destination);
    await audio.audioWorklet.addModule("pcm.js");
    const worklet = new AudioWorkletNode(audio, "caption-pcm", { numberOfOutputs: 0 });
    const session = {
      tabId, sessionId, audio, stream, worklet, queue: [], abort: new AbortController(),
      lastContact: performance.now(),
    };
    recording = session;
    worklet.port.onmessage = ({ data }) => collect(session, data);
    source.connect(worklet);
    stream.getAudioTracks()[0].addEventListener("ended", () => void stop(session), { once: true });
    await audio.resume();
    session.watchdog = setInterval(() => {
      if (performance.now() - session.lastContact > 5000) void stop(session);
    }, 1000);
    return { ok: true };
  } catch (error) {
    if (recording?.sessionId === sessionId) recording = undefined;
    stream?.getTracks().forEach((track) => track.stop());
    if (audio) await audio.close().catch(() => {});
    return { ok: false, error: `无法采集标签页声音。 ${error.message}` };
  }
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message.to !== "offscreen") return;
  const session = recording;
  if (message.type === "current") {
    reply(session ? { tabId: session.tabId, sessionId: session.sessionId } : null);
    return;
  }
  if (message.type === "start") {
    start(message).then(reply);
    return true;
  }
  if (!session) return;
  if (message.type === "playback" && sender.tab?.id === session.tabId &&
      message.sessionId === session.sessionId) {
    if (session.playback?.epoch !== message.state.epoch) finishBlock(session);
    session.playback = message.state;
    session.lastContact = performance.now();
  }
  const stopSession = message.type === "stop" && message.sessionId === session.sessionId;
  const stopTab = message.type === "stopTab" && message.tabId === session.tabId;
  if (stopSession || stopTab) {
    stop(session).then(reply);
    return true;
  }
});
