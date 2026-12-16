'use strict';

const id = name => document.getElementById(name);
const sayEngine = window.speechSynthesis;
const token = document.body.dataset.token;
let active;
let openingMic = false;
let stopping = Promise.resolve();
const firstAsk = id('ask').textContent;  // a new Start begins at the first pretend ask

const real = document.body.dataset.mode === 'real';

const store = (() => { try { return window.sessionStorage || null; } catch { return null; } })();
let unsettled = (() => { try { return store?.getItem('voice-review-op') || null; } catch { return null; } })();
function settle(op) {
  unsettled = op;
  try {
    if (op) store?.setItem('voice-review-op', op);
    else store?.removeItem('voice-review-op');
  } catch {}
}

const NOVELTY = /\b(bad ?news|bells|bubbles|cellos|good ?news|jester|organ|superstar|trinoids|whisper|wobble|zarvox|albert|fred|junior|ralph|kathy|bahh|boing)\b/i;


function bestVoice() {
  const own = (navigator.language || '').replace('_', '-').toLowerCase();
  const rank = v => {
    const label = `${v.name} ${v.voiceURI}`;
    const lang = v.lang.replace('_', '-').toLowerCase();
    const quality = /premium/i.test(label) ? 0 : /enhanced/i.test(label) ? 1 : 2;
    return quality * 3 + (lang === own ? 0 : lang === 'en-us' ? 1 : 2);
  };
  const english = (sayEngine?.getVoices() || [])
    .filter(v => v.localService && /^en\b/i.test(v.lang) && !NOVELTY.test(`${v.name} ${v.voiceURI}`));
  return english.reduce((best, v) => (!best || rank(v) < rank(best) ? v : best), null);
}

function showVoice() {
  const voice = bestVoice();
  id('voice').textContent = voice
    ? 'Voice: ' + voice.name + (/premium|enhanced/i.test(`${voice.name} ${voice.voiceURI}`) ? ''
      : '. For a more natural one, download an Enhanced or Premium English voice in Settings › '
        + 'Accessibility › Spoken Content › Voices, then reload.')
    : 'Voice: no English on-device voice found yet.';
  return voice;
}

async function post(action, body = new Uint8Array(), epoch, keepalive = false) {
  const headers = {'X-Voice-Review': token};
  if (epoch) headers['X-Voice-Epoch'] = epoch;
  const result = await fetch('/voice-review/' + action, {method: 'POST', headers, body, keepalive});
  const response = await result.json();
  if (!result.ok) {
    const error = Error(response.error || 'Voice review disconnected.');
    error.reload = response.reload;
    throw error;
  }
  return response;
}

function buttons(phase) {
  id('start').disabled = phase !== 'idle' || openingMic;
  id('stop').disabled = phase === 'idle';
  id('send').disabled = phase !== 'listen';
  id('read').hidden = phase !== 'prompt' || !(active?.control || active?.final);
  id('continue').hidden = phase !== 'prompt';
  id('interrupt').hidden = !['prompt', 'reading'].includes(phase) || !active?.control?.proposal;
}

function closeCapture(run) {
  if (!run.capture) return;
  const {mic, source, node} = run.capture;
  run.capture = null;
  mic.getTracks().forEach(track => track.stop());
  source?.disconnect();
  if (node) {
    node.port.onmessage = null;
    node.disconnect();
  }
}

function release(status) {
  const run = active;
  active = null;
  if (run) {
    run.speech?.(false);
    sayEngine.cancel();
    closeCapture(run);
    run.ctx.close().catch(() => {});
    if (run.serverRequest) {
      stopping = run.serverRequest.catch(() => {})
        .then(() => post('stop', undefined, undefined, true)).catch(() => {});
    }
  }
  id('prompt').textContent = '';
  id('partial').textContent = '';
  id('status').textContent = openingMic
    ? 'Stopped. Close the microphone prompt before starting again.' : status;
  buttons('idle');
}

function pieces(text) {
  const out = [];

  for (const sentence of text.match(/\S[\s\S]*?(?:[.!?]+(?=\s|$)|$)/g) || [text]) {
    let rest = sentence.trim();
    while (rest.length > 160) {
      const space = rest.lastIndexOf(' ', 160);
      const at = space > 40 ? space : 160;
      out.push(rest.slice(0, at));
      rest = rest.slice(at).trim();
    }
    if (rest) out.push(rest);
  }
  return out.length ? out : [text];
}

async function speech(run, text) {
  for (const piece of pieces(text)) {
    if (!await utter(run, piece)) return false;
  }
  return true;
}

function utter(run, text) {
  return new Promise(resolve => {
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.voice = run.voice;
    utterance.lang = run.voice.lang;
    const timer = setTimeout(() => finish(false), 15000);
    function finish(ok) {
      if (run.speech !== finish) return;
      clearTimeout(timer);
      run.speech = null;
      resolve(ok);
    }
    run.speech = finish;
    utterance.onend = () => finish(true);
    utterance.onerror = () => finish(false);
    try {
      sayEngine.speak(utterance);
    } catch {
      finish(false);
    }
  });
}

async function requestMic(run) {
  openingMic = true;
  try {
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}
    });
    if (active === run) run.capture = {mic};
    else mic.getTracks().forEach(track => track.stop());
  } finally {
    openingMic = false;
    if (!active) {
      id('status').textContent = 'Stopped. Tap Start to try again.';
      buttons('idle');
    }
  }
}

async function listen(run, control = {}) {
  run.phase = 'opening';
  buttons('opening');
  run.pending = [];
  run.force = false;
  id('status').textContent = 'Checking the voice review…';
  try {
    const body = JSON.stringify(control);
    if (!run.serverRequest) {
      await stopping;
      if (active !== run) return;
      const initial = await (run.serverRequest = post('start'));
      if (active !== run) return;
      if (initial.mock) {
        respond(run, initial);
        return;
      }
    } else {
      await (run.serverRequest = post('prepare', body));
      if (active !== run) return;
    }

    id('status').textContent = 'Waiting for the microphone…';
    await requestMic(run);
    if (active !== run) return;
    const capture = run.capture;
    if (!await run.audioReady) throw Error('Browser audio is unavailable.');
    if (active !== run) return;
    capture.source = run.ctx.createMediaStreamSource(capture.mic);
    capture.node = new AudioWorkletNode(run.ctx, 'review-pcm');
    capture.node.port.onmessage = e => {
      if (run.capture === capture) frame(run, e.data);
    };
    capture.source.connect(capture.node).connect(run.ctx.destination);

    const result = await (run.serverRequest = post('listen', body));
    if (active !== run) return;
    run.epoch = result.epoch;
    run.phase = 'listen';
    run.acceptAfter = performance.now() + 250;
    id('prompt').textContent = '';
    if (control.proposal?.op && result.state === 'confirming') settle(control.proposal.op);
    id('status').textContent = result.hint || (result.state === 'confirming'
      ? 'Say “Confirm” to mock-save, or say a corrected day.'
      : 'Listening. Send can finish this turn.');
    buttons('listen');
  } catch (err) {
    if (active !== run) return;
    const message = err.name === 'NotAllowedError'
      ? 'Microphone access was denied. Allow it in Safari or browser settings.'
      : err.message || 'The microphone could not start.';
    release(err.reload ? message : message + ' Tap Start to retry.');
  }
}

function resumeAudio(run) {
  run.audioReady = run.ctx.resume()
    .then(() => run.worklet ??= run.ctx.audioWorklet.addModule('/voice-review-pcm.js'))
    .then(() => true, () => false);
}

async function readPrompt(run) {
  resumeAudio(run);
  run.phase = 'reading';
  buttons('reading');
  id('status').textContent = 'Reading aloud…';
  const text = id(run.control ? 'prompt' : 'ask').textContent;
  const heard = await speech(run, text);
  if (active !== run || run.phase !== 'reading') return;
  if (heard) {
    await listen(run, run.control);
  } else {
    sayEngine.cancel();
    run.phase = 'prompt';
    buttons('prompt');
    id('status').textContent = 'Reading stopped. Read the question on screen, then tap Continue.';
  }
}


function respond(run, result) {
  id('partial').textContent = result.partial || '';
  if (result.ask) id('ask').textContent = result.ask;
  if (result.say || result.end) settle(null);  // the confirmation turn, if any, has its answer
  if (result.receipt && result.receipt.id !== run.receipt) showReceipt(run, result.receipt);
  if (result.mock || result.end) {
    endReview(run, result);
    return;
  }
  if (!result.say) return;
  closeCapture(run);
  run.control = result.proposal ? {proposal: result.proposal} : {};
  id('prompt').textContent = result.say;
  readPrompt(run);
}

const ended = result => result.end || 'Mock saved once: ' + result.mock;


async function endReview(run, result) {
  closeCapture(run);
  run.control = null;
  run.final = result;
  run.phase = 'reading';
  buttons('reading');
  id('prompt').textContent = result.say || '';
  id('status').textContent = 'Reading aloud…';
  const heard = !result.say || await speech(run, result.say);
  if (active !== run || run.phase !== 'reading') return;
  if (heard) {
    release(ended(result));
    return;
  }
  sayEngine.cancel();
  run.phase = 'prompt';
  buttons('prompt');
  id('status').textContent = 'Reading stopped. Read the receipt on screen, then tap Continue.';
}

function showReceipt(run, receipt) {
  run.receipt = receipt.id;
  const item = document.createElement('li');
  const link = document.createElement('a');
  link.href = '/?answered=' + encodeURIComponent(receipt.id);
  link.textContent = 'Undo or check delivery';
  item.append(`Recorded: ${receipt.choice}, for ${receipt.desk}. `, link);
  id('receipts').append(item);
}


async function startReal(run) {
  resumeAudio(run);
  run.phase = 'opening';
  buttons('opening');
  id('status').textContent = 'Checking HQ for your open asks…';
  const body = unsettled ? JSON.stringify({after: unsettled}) : new Uint8Array();
  const checking = speech(run, 'Checking your asks.');  // inside the tap, before any await
  try {
    await stopping;
    if (active !== run) return;
    const [result] = await Promise.all([run.serverRequest = post('start', body), checking]);
    settle(null);
    if (active === run) respond(run, result);
  } catch (err) {
    if (active === run) release((err.message || 'Voice review disconnected.') + (err.reload ? '' : ' Tap Start to retry.'));
  }
}

async function pump(run) {
  if (run.busy || run.phase !== 'listen') return;
  if (!run.pending.length && !run.force) return;
  run.busy = true;
  try {
    const frame = run.pending.shift();
    if (!frame) run.force = false;
    const result = await post(frame ? 'audio' : 'send', frame, run.epoch);
    if (active === run) respond(run, result);
  } catch (err) {
    if (active === run) release(err.message + ' Tap Start to retry.');
  } finally {
    run.busy = false;
    if (active === run) pump(run);
  }
}

function frame(run, data) {
  if (run.phase !== 'listen' || run.force || performance.now() < run.acceptAfter) return;
  if (run.pending.length >= 12) {
    release('The voice connection fell behind. Tap Start to retry.');
    return;
  }
  run.pending.push(data);
  pump(run);
}

id('start').addEventListener('click', async () => {
  if (active || openingMic) return;
  const voice = showVoice();
  if (!voice || !window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    id('status').textContent = 'Voice review needs HTTPS, a microphone and an English on-device voice.';
    return;
  }
  let ctx;
  try {
    ctx = new AudioContext();
  } catch {
    id('status').textContent = 'Browser audio is unavailable.';
    return;
  }
  const run = {ctx, voice, pending: []};
  active = run;
  if (real) {
    await startReal(run);
    return;
  }
  id('ask').textContent = firstAsk;
  await readPrompt(run);
});
showVoice();
sayEngine?.addEventListener?.('voiceschanged', showVoice);
id('read').addEventListener('click', () => {
  if (active?.phase !== 'prompt') return;
  if (active.final) endReview(active, active.final);
  else readPrompt(active);
});
id('continue').addEventListener('click', () => {
  if (active?.phase !== 'prompt') return;
  if (active.final) {
    release(ended(active.final));
    return;
  }
  resumeAudio(active);
  listen(active, active.control);
});
id('send').addEventListener('click', () => {
  if (active?.phase !== 'listen') return;
  active.force = true;
  pump(active);
});
id('interrupt').addEventListener('click', () => {
  const run = active;
  if (!run?.control?.proposal || !['prompt', 'reading'].includes(run.phase)) return;
  run.speech?.(false);
  sayEngine.cancel();
  resumeAudio(run);
  listen(run, {interrupt: true});
});
id('stop').addEventListener('click', () => release('Stopped. Tap Start to try again.'));
document.addEventListener('visibilitychange', () => {
  if (!document.hidden || !active || active.phase === 'prompt') return;
  if (active.phase === 'reading') {
    active.speech?.(false);
    sayEngine.cancel();
    return;
  }
  release('Paused when the page left the foreground. Tap Start to retry.');
});
window.addEventListener('pagehide', () => {
  if (active) release('Stopped.');
});
