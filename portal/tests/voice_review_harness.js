'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const LOCAL_US = {name: 'Samantha', voiceURI: 'com.apple.voice.compact.en-US.Samantha',
                  lang: 'en-US', localService: true};

const ASK1 = 'For this practice ask, should we meet on Tuesday or Wednesday?';
const ASK2 = 'Second practice ask. The design review moved to next week, and last week\'s notes are ' +
  'still open. Nothing changes until you answer. Should the follow-up call be in the morning or the afternoon?';

function page({voices = [LOCAL_US], language = 'en-US', mode, storage} = {}) {
  const events = [];
  const requests = [];
  const elements = new Map();
  const node = () => ({
    textContent: '', disabled: false, hidden: false, children: [], href: '',
    addEventListener(type, handler) { this[type] = handler; },
    append(...parts) { this.children.push(...parts); },
  });
  const element = id => {
    if (!elements.has(id)) elements.set(id, node());
    return elements.get(id);
  };
  const tracks = [];
  const nodes = [];
  const replies = [];
  const starts = [];   // the server's replies to Start, in real mode
  const listens = [];  // and to listen, when a test names one
  let clock = 0;
  let allowed = false;  // after the first Allow, the browser grants the mic without a prompt
  const newTrack = () => {
    const track = {stopped: false, stop() { this.stopped = true; events.push('track stopped'); }};
    tracks.push(track);
    return track;
  };
  const errors = {};
  const document = {
    getElementById: element, body: {dataset: mode ? {mode} : {}}, hidden: false, createElement: node,
    addEventListener(type, handler) { this[type] = handler; },
  };
  let speaking;
  const spoken = [];
  const synthesis = {
    voices,
    getVoices() { return this.voices; },
    addEventListener(type, handler) { this['on' + type] = handler; },
    speak(utterance) {
      assert.equal(tracks.some(track => !track.stopped), false, 'capture overlaps speech');
      speaking = utterance;
      spoken.push(utterance);
      events.push('speech');
    },
    cancel() { speaking = null; },
  };
  const context = {
    document,
    window: {speechSynthesis: synthesis, isSecureContext: true, addEventListener() {}, sessionStorage: storage},
    navigator: {language, mediaDevices: {getUserMedia() {
      assert.ok(!speaking, 'microphone requested during playback');
      events.push('permission');
      if (allowed) {
        const track = newTrack();
        return Promise.resolve({getTracks: () => [track]});
      }
      return new Promise((resolve, reject) => requests.push({resolve, reject}));
    }}},
    AudioContext: class {
      resume() { return Promise.resolve(); }
      close() { return Promise.resolve(); }
      get audioWorklet() { return {addModule: async () => {}}; }
      createMediaStreamSource() { return {connect: node => node, disconnect() {}}; }
    },
    AudioWorkletNode: class {
      constructor() { this.port = {}; nodes.push(this); }
      connect() {}
      disconnect() {}
    },
    SpeechSynthesisUtterance: class { constructor(text) { this.text = text; } },
    setTimeout: () => 1, clearTimeout() {},
    performance: {now: () => (clock += 1000)},  // each call is a second later
    fetch: async (url, {body}) => {
      const action = url.split('/').pop();
      events.push(action);
      if (action === 'listen' || action === 'prepare') events.push(JSON.parse(body));
      if (action === 'start' && typeof body === 'string') events.push(JSON.parse(body));
      if (errors[action]) return {ok: false, json: async () => errors[action]};
      const reply = ['send', 'audio'].includes(action) ? replies.shift() || {}
        : action === 'start' && starts.length ? starts.shift()
        : action === 'listen' && listens.length ? listens.shift() : {epoch: 'turn'};
      return {ok: true, json: async () => reply};
    },
  };
  element('ask').textContent = ASK1;
  vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), context);
  return {
    element, events, replies, errors, spoken, starts, listens,
    voicesChanged(list) {
      synthesis.voices = list;
      synthesis.onvoiceschanged();
    },
    visibility(hidden) {
      document.hidden = hidden;
      document.visibilitychange();
    },
    finish(result = 'end') {
      const utterance = speaking;
      speaking = null;
      events.push(result);
      utterance['on' + result]();
    },
    grant() {
      const track = newTrack();
      allowed = true;
      requests.shift().resolve({getTracks: () => [track]});
      return track;
    },

    async hear(reply) {
      replies.push(reply);
      nodes.at(-1).port.onmessage({data: new Uint8Array(2)});
      await tick();
    },
    micLive: () => tracks.some(track => !track.stopped),
    speaking: () => speaking,
    deny() { requests.shift().reject(Object.assign(new Error(), {name: 'NotAllowedError'})); },
  };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

async function startup() {
  const ui = page();
  ui.element('start').click();
  await tick();
  assert.deepEqual(ui.events, ['speech'], 'Start must leave permission alone until narration ends');
  ui.finish();
  await tick();
  assert.deepEqual(ui.events, ['speech', 'end', 'start', 'permission']);
  ui.grant();
  await tick();
  assert.deepEqual(ui.events.slice(4), ['listen', {}]);
  assert.match(ui.element('status').textContent, /Listening/);
}

async function speechFailure() {
  const ui = page();
  ui.element('start').click();
  ui.finish('error');
  await tick();
  assert.deepEqual(ui.events, ['speech', 'error']);
  assert.match(ui.element('status').textContent, /Reading stopped/);
  assert.equal(ui.element('continue').hidden, false);
  ui.element('continue').click();
  await tick();
  ui.grant();
  await tick();
  assert.match(ui.element('status').textContent, /Listening/);
}

async function permissionDenied() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.deny();
  await tick();
  assert.deepEqual(ui.events, ['speech', 'end', 'start', 'permission', 'stop']);
  assert.match(ui.element('status').textContent, /Microphone access was denied/);
  assert.equal(ui.element('start').disabled, false);
}

async function permissionGrantedAfterStop() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.element('stop').click();
  assert.equal(ui.element('start').disabled, true);
  ui.element('start').click();
  const track = ui.grant();
  await tick();
  assert.equal(track.stopped, true);
  assert.deepEqual(ui.events, ['speech', 'end', 'start', 'permission', 'stop', 'track stopped']);
  assert.match(ui.element('status').textContent, /Stopped/);
  assert.equal(ui.element('start').disabled, false);
}

async function hearAll(ui) {
  const pieces = [];
  while (ui.speaking()) {
    assert.equal(ui.micLive(), false, 'microphone live during playback');
    pieces.push(ui.speaking().text);
    ui.finish();
    await tick();
  }
  return pieces;
}

async function twoAsksWithoutTaps() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  assert.match(ui.element('status').textContent, /Listening/);

  await ui.hear({state: 'followup', say: 'Which day should I propose, Tuesday or Wednesday?'});
  assert.equal(ui.micLive(), false);
  assert.match(ui.element('status').textContent, /Reading aloud/);
  assert.deepEqual(await hearAll(ui), ['Which day should I propose, Tuesday or Wednesday?']);
  assert.deepEqual(ui.events.slice(-6), ['end', 'prepare', {}, 'permission', 'listen', {}]);
  assert.match(ui.element('status').textContent, /Listening/);

  const proposal = {nonce: 'first'};
  await ui.hear({state: 'readback', say: 'My proposed answer is Tuesday. Is that right?', proposal});
  assert.deepEqual(await hearAll(ui), ['My proposed answer is Tuesday.', 'Is that right?']);
  assert.deepEqual(ui.events.slice(-5), ['prepare', {proposal}, 'permission', 'listen', {proposal}]);

  const receipt = 'Practice receipt: Tuesday, not saved anywhere. Next practice ask. ' + ASK2;
  await ui.hear({state: 'idle', say: receipt, ask: ASK2});
  assert.equal(ui.element('ask').textContent, ASK2);
  const heard = await hearAll(ui);
  assert.deepEqual(heard, ['Practice receipt: Tuesday, not saved anywhere.', 'Next practice ask.',
    'Second practice ask.', 'The design review moved to next week, and last week\'s notes are still open.',
    'Nothing changes until you answer.', 'Should the follow-up call be in the morning or the afternoon?']);
  assert.deepEqual(ui.events.slice(-5), ['prepare', {}, 'permission', 'listen', {}]);

  const second = {nonce: 'second'};
  await ui.hear({state: 'readback', say: 'My proposed answer is Morning. Is that right?', proposal: second, ask: ASK2});
  await hearAll(ui);
  assert.deepEqual(ui.events.slice(-2), ['listen', {proposal: second}]);
  await ui.hear({state: 'written', say: 'Practice receipt: Morning, not saved anywhere. Both practice asks are done.',
                 mock: 'Tuesday, Morning', ask: ASK2});
  assert.deepEqual(await hearAll(ui), ['Practice receipt: Morning, not saved anywhere.',
                                       'Both practice asks are done.']);
  await tick();
  assert.match(ui.element('status').textContent, /Mock saved once: Tuesday, Morning/);
  assert.equal(ui.events.at(-1), 'stop');
  assert.equal(ui.micLive(), false);
  assert.equal(ui.events.filter(e => e === 'send').length, 0, 'no Send tap needed');
}

async function newStartBeginsAtTheFirstAsk() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  await ui.hear({state: 'idle', say: 'Practice receipt: Tuesday, not saved anywhere. Next practice ask. ' + ASK2,
                 ask: ASK2});
  assert.equal(ui.element('ask').textContent, ASK2);
  ui.element('stop').click();
  await tick();
  ui.element('start').click();
  assert.equal(ui.speaking().text, ASK1);
  assert.equal(ui.element('ask').textContent, ASK1);
}

async function correctAnswerDuringReadback() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  const proposal = {nonce: 'first'};
  await ui.hear({state: 'readback', say: 'My proposed answer is Tuesday. Is that right?', proposal});
  assert.equal(ui.element('interrupt').hidden, false);
  ui.element('interrupt').click();
  await tick();
  assert.equal(ui.speaking(), null);
  assert.deepEqual(ui.events.slice(-5),
    ['prepare', {interrupt: true}, 'permission', 'listen', {interrupt: true}]);
  assert.match(ui.element('status').textContent, /Listening/);
}

async function longPlaybackIsSplit() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  const run = Array.from({length: 40}, (_, i) => 'word' + i).join(' ');
  const say = 'Short one. ' + run + ' ' + run + '? Last.';
  await ui.hear({state: 'followup', say});
  const heard = await hearAll(ui);
  assert.ok(heard.length >= 4, 'one utterance per sentence, long ones cut');
  assert.ok(heard.every(piece => piece.length <= 160), 'no piece near the 15 s timeout');
  assert.equal(heard.join(' '), say);
  assert.match(ui.element('status').textContent, /Listening/);
}

async function playbackErrorOffersContinue() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  const proposal = {nonce: 'first'};
  await ui.hear({state: 'readback', say: 'My proposed answer is Tuesday. Is that right?', proposal});
  ui.finish();
  await tick();
  const before = ui.events.length;
  ui.finish('error');
  await tick();
  assert.deepEqual(ui.events.slice(before), ['error'], 'no mic after a failed playback');
  assert.match(ui.element('status').textContent, /Reading stopped/);
  assert.equal(ui.element('continue').hidden, false);
  assert.equal(ui.element('read').hidden, false);
  assert.equal(ui.element('interrupt').hidden, false);
  ui.element('read').click();
  assert.equal(ui.speaking().text, 'My proposed answer is Tuesday.');
  ui.finish('error');
  await tick();
  ui.element('continue').click();
  await tick();
  assert.deepEqual(ui.events.slice(-5), ['prepare', {proposal}, 'permission', 'listen', {proposal}]);
  assert.match(ui.element('status').textContent, /Listening/);
}

async function finalReceiptErrorOffersContinue() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  const say = 'Practice receipt: Morning, not saved anywhere. Both practice asks are done.';
  await ui.hear({state: 'written', say, mock: 'Tuesday, Morning'});
  ui.finish('error');
  await tick();
  assert.match(ui.element('status').textContent, /Reading stopped.*Continue/);
  assert.equal(ui.element('prompt').textContent, say, 'the receipt stays on screen');
  assert.equal(ui.element('continue').hidden, false);
  assert.equal(ui.element('read').hidden, false);
  assert.notEqual(ui.events.at(-1), 'stop');
  assert.equal(ui.micLive(), false);
  ui.element('read').click();
  assert.deepEqual(await hearAll(ui), ['Practice receipt: Morning, not saved anywhere.', 'Both practice asks are done.']);
  await tick();
  assert.match(ui.element('status').textContent, /Mock saved once: Tuesday, Morning/);

  const again = page();
  again.element('start').click();
  again.finish();
  await tick();
  again.grant();
  await tick();
  await again.hear({state: 'written', say, mock: 'Tuesday, Morning'});
  again.finish('error');
  await tick();
  again.element('continue').click();
  await tick();
  assert.match(again.element('status').textContent, /Mock saved once: Tuesday, Morning/);
  assert.equal(again.events.at(-1), 'stop');
}

async function splitterLosesNoText() {
  for (const say of ['? Leading question mark. Then text.', '… an ellipsis first. Then more!',
                     '!!! Loud start?! Yes.', 'It costs 3.5 hours. Fine?', '.', 'No end punctuation',
                     'Twice..  Spaced   out?  Done.']) {
    const ui = page();
    ui.element('start').click();
    ui.finish();
    await tick();
    ui.grant();
    await tick();
    await ui.hear({state: 'followup', say});
    const heard = await hearAll(ui);
    assert.equal(heard.join(' ').replace(/\s+/g, ' '), say.replace(/\s+/g, ' '), JSON.stringify(say));
  }
}

async function expiredPrompt() {
  const ui = page();
  ui.element('start').click();
  ui.finish();
  await tick();
  ui.grant();
  await tick();
  const proposal = {nonce: 'expired'};
  ui.errors.prepare = {error: 'This voice review expired.'};
  await ui.hear({state: 'readback', say: 'Confirm Tuesday?', proposal});
  ui.finish();
  await tick();
  await tick();
  assert.deepEqual(ui.events.slice(-3), ['prepare', {proposal}, 'stop']);
  assert.match(ui.element('status').textContent, /expired.*Tap Start/);
}

async function expiredPageToken() {
  const ui = page();
  ui.errors.start = {error: 'This voice review page expired. Reload it to begin again.', reload: true};
  ui.element('start').click();
  ui.finish();
  await tick();
  assert.deepEqual(ui.events, ['speech', 'end', 'start', 'stop']);
  assert.match(ui.element('status').textContent, /expired.*Reload/);
}

const voice = (name, voiceURI, lang = 'en-US', localService = true) => ({name, voiceURI, lang, localService});

async function picksBestVoice() {
  const novelty = voice('Fred', 'com.apple.speech.synthesis.voice.Fred');
  const badNews = voice('Bad News', 'com.apple.speech.synthesis.voice.BadNews');
  const compact = voice('Samantha', 'com.apple.voice.compact.en-US.Samantha');
  const enhancedGB = voice('Serena (Enhanced)', 'com.apple.voice.enhanced.en-GB.Serena', 'en-GB');
  const premiumAU = voice('Lee (Premium)', 'com.apple.voice.premium.en-AU.Lee', 'en-AU');
  const premiumUS = voice('Zoe (Premium)', 'com.apple.voice.premium.en-US.Zoe');
  const network = voice('Google US English Premium', 'Google US English', 'en-US', false);
  const french = voice('Amélie (Premium)', 'com.apple.voice.premium.fr-CA.Amelie', 'fr-CA');
  const pick = (voices, language) => {
    const ui = page({voices, language});
    ui.element('start').click();
    return [ui.spoken[0]?.voice, ui.element('voice').textContent, ui.element('status').textContent];
  };

  const [chosen, label] = pick([novelty, network, french, compact, enhancedGB, premiumAU, premiumUS]);
  assert.equal(chosen, premiumUS, 'Premium in the reader\'s own English first');
  assert.equal(label, 'Voice: Zoe (Premium)');
  assert.equal(pick([novelty, compact, enhancedGB, premiumAU])[0], premiumAU, 'Premium before Enhanced');
  assert.equal(pick([novelty, compact, enhancedGB])[0], enhancedGB, 'Enhanced before an ordinary voice');
  assert.equal(pick([premiumAU, premiumUS], 'en-AU')[0], premiumAU, 'the reader\'s own region first');
  assert.equal(pick([premiumAU, premiumUS], 'fr-FR')[0], premiumUS, 'then en-US');
  const daniel = voice('Daniel', 'com.apple.voice.compact.en-GB.Daniel', 'en-GB');
  const [plain, hint] = pick([badNews, daniel, novelty, compact]);
  assert.equal(plain, compact, 'en-US before other English; novelty voices skipped');
  assert.match(hint, /^Voice: Samantha\. For a more natural one, download an Enhanced or Premium/);
  const [none, missing, status] = pick([novelty, badNews, network, french]);
  assert.equal(none, undefined, 'no novelty, network or non-English fallback');
  assert.equal(missing, 'Voice: no English on-device voice found yet.');
  assert.match(status, /English on-device voice/);
}

async function voicesArriveLater() {
  const ui = page({voices: []});
  assert.equal(ui.element('voice').textContent, 'Voice: no English on-device voice found yet.');
  const premium = voice('Ava (Premium)', 'com.apple.voice.premium.en-US.Ava');
  ui.voicesChanged([LOCAL_US, premium]);
  assert.equal(ui.element('voice').textContent, 'Voice: Ava (Premium)');
  ui.element('start').click();
  assert.equal(ui.spoken[0].voice, premium);
  assert.equal(ui.spoken[0].lang, 'en-US');
  await tick();
  assert.deepEqual(ui.events, ['speech']);
}

async function startBeforeVoicesArrive() {
  const ui = page({voices: []});
  ui.element('start').click();
  await tick();
  assert.deepEqual(ui.events, [], 'no speech and no permission without a voice');
  assert.match(ui.element('status').textContent, /English on-device voice/);
  ui.voicesChanged([LOCAL_US]);
  ui.element('start').click();
  assert.equal(ui.spoken[0].voice, LOCAL_US);
}


const REAL_ASK = {state: 'idle', say: 'From Tooling / tooling. Ship it? The options are. A: Yes B: No Say an option, or say repeat, skip or stop.',
                  ask: 'Tooling / tooling: Ship it?\nA: Yes B: No', hint: 'Listening. Say an option, or repeat, skip or stop.',
                  proposal: null, end: null, receipt: null};
const OP = 'a'.repeat(24);

async function realStart(ui) {
  ui.starts.push(REAL_ASK);
  ui.listens.push({epoch: 'turn', state: 'answering', hint: REAL_ASK.hint});
  ui.element('start').click();
  assert.equal(ui.speaking().text, 'Checking your asks.', 'spoken inside the tap');
  assert.equal(ui.element('ask').textContent, 'Tap Start to hear your first open ask.');
  await tick();
  ui.finish();
  await tick();
  assert.equal(ui.element('ask').textContent, REAL_ASK.ask);
  assert.ok(ui.events.includes('start'));
  assert.equal(ui.events.includes('permission'), false, 'no mic before the ask is read');
  const heard = await hearAll(ui);
  assert.equal(heard.join(' '), REAL_ASK.say);
  await tick();
  assert.equal(ui.events.at(-1), 'permission', 'the mic opens only after the ask is read');
  ui.grant();
  await tick();
  assert.equal(ui.element('status').textContent, REAL_ASK.hint);
}

function realPage(storage) {
  const ui = page({mode: 'real', storage});
  ui.element('ask').textContent = 'Tap Start to hear your first open ask.';
  return ui;
}

async function realAskToReceiptWithoutTaps() {
  const ui = realPage();
  await realStart(ui);
  const proposal = {nonce: 'n', op: OP, ask: 'x', choice: 'A'};
  await ui.hear({...REAL_ASK, state: 'readback', proposal,
                 say: 'For Tooling / tooling: Ship it? Proposed answer: A. Yes Say Confirm to record it, or say another option.'});
  ui.listens.push({epoch: 'turn2', state: 'confirming', hint: 'Say “Confirm” to record this answer, or say another option.'});
  await hearAll(ui);
  await tick();
  assert.deepEqual(ui.events.slice(-2), ['listen', {proposal}]);
  assert.match(ui.element('status').textContent, /record this answer/);
  await ui.hear({state: 'done', say: 'Recorded on HQ: A, for Tooling / tooling. There are no more asks to review by voice.',
                 end: 'No more asks to review by voice.', ask: '', receipt: {id: OP, choice: 'A', desk: 'Tooling / tooling'}});
  const [item] = ui.element('receipts').children;
  assert.equal(item.children[0], 'Recorded: A, for Tooling / tooling. ');
  assert.equal(item.children[1].href, '/?answered=' + OP);
  assert.equal(item.children[1].textContent, 'Undo or check delivery');
  assert.deepEqual(await hearAll(ui), ['Recorded on HQ: A, for Tooling / tooling.',
                                       'There are no more asks to review by voice.']);
  await tick();
  assert.equal(ui.element('status').textContent, 'No more asks to review by voice.');
  assert.equal(ui.events.at(-1), 'stop');
  assert.equal(ui.micLive(), false);
  assert.equal(ui.events.filter(e => e === 'send').length, 0, 'no Send tap needed');
}

async function realLostConfirmIsNamedOnRestart() {
  const ui = realPage();
  await realStart(ui);
  const proposal = {nonce: 'n', op: OP};
  ui.listens.push({epoch: 'turn2', state: 'confirming'});
  await ui.hear({...REAL_ASK, state: 'readback', proposal, say: 'Proposed answer: A.'});
  await hearAll(ui);
  await tick();
  ui.errors.audio = {error: 'Voice review disconnected.'};
  await ui.hear({});
  await tick();
  assert.match(ui.element('status').textContent, /disconnected.*Tap Start/);
  delete ui.errors.audio;
  ui.starts.push({...REAL_ASK, say: 'Your last confirmation was recorded: A, for Tooling / tooling. ' + REAL_ASK.say});
  ui.element('start').click();
  await tick();
  await tick();
  const at = ui.events.lastIndexOf('start');
  assert.deepEqual(ui.events[at + 1], {after: OP}, 'the lost operation is named, not replayed');
  assert.equal(ui.events.slice(at).includes('audio'), false);
  ui.finish();
  await tick();
  const heard = await hearAll(ui);
  assert.match(heard[0], /^Your last confirmation was recorded/);

  ui.element('stop').click();
  await tick();
  ui.starts.push(REAL_ASK);
  ui.element('start').click();
  await tick();
  await tick();
  assert.notDeepEqual(ui.events.at(-1), {after: OP});
}

async function realLostConfirmSurvivesReload() {
  const saved = new Map([['voice-review-op', OP]]);
  const storage = {getItem: k => saved.get(k) ?? null, setItem: (k, v) => saved.set(k, v), removeItem: k => saved.delete(k)};
  const ui = realPage(storage);
  ui.starts.push(REAL_ASK);
  ui.element('start').click();
  await tick();
  assert.deepEqual(ui.events.slice(0, 3), ['speech', 'start', {after: OP}]);
  ui.finish();
  await tick();
  assert.equal(saved.has('voice-review-op'), false, 'settled once HQ answered the Start');
}

async function realStopByVoiceEnds() {
  const ui = realPage();
  await realStart(ui);
  await ui.hear({...REAL_ASK, say: 'Stopping the review.', end: 'Stopped by voice. Nothing more was recorded.'});
  await hearAll(ui);
  await tick();
  assert.equal(ui.element('status').textContent, 'Stopped by voice. Nothing more was recorded.');
  assert.equal(ui.events.at(-1), 'stop');
  assert.equal(ui.micLive(), false);
}

async function realStartFailureReleases() {
  const ui = realPage();
  ui.errors.start = {error: 'Another page is reviewing your asks.'};
  ui.element('start').click();
  await tick();
  await tick();
  assert.equal(ui.speaking(), null, 'the checking line stops with the review');
  assert.match(ui.element('status').textContent, /Another page is reviewing your asks\. Tap Start/);
  assert.equal(ui.events.includes('permission'), false);
}

(async () => {
  for (const scenario of [startup, speechFailure, permissionDenied, permissionGrantedAfterStop,
                          twoAsksWithoutTaps, newStartBeginsAtTheFirstAsk, correctAnswerDuringReadback, longPlaybackIsSplit,
                          playbackErrorOffersContinue, finalReceiptErrorOffersContinue,
                          splitterLosesNoText, expiredPrompt, expiredPageToken, picksBestVoice,
                          voicesArriveLater, startBeforeVoicesArrive, realAskToReceiptWithoutTaps,
                          realLostConfirmIsNamedOnRestart, realLostConfirmSurvivesReload, realStopByVoiceEnds,
                          realStartFailureReleases]) {
    await scenario();
    console.log(scenario.name + ' passed');
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
