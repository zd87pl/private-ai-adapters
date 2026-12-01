// The box on Home that answers with a model on this computer, walked in a browser against the
// real app, with a stand-in in the place of the model's program.
//
// Run it from the top of the repository (after "npm install --no-save playwright@1.63.0"
// and "npx playwright install chromium"):
//
//   GATE_PYTHON=.venv/bin/python node tests/browser/journey_answers.js
//
// Options (environment), all optional:
//   GATE_PYTHON           the Python that has wdva installed (default: python3)
//   GATE_BROWSER          chromium (default), webkit or firefox
//   GATE_SHOTS            where the screenshots go (default: shots/ next to this file)
//   GATE_SCALE            device scale factor of the screenshots (default: 1)
//   GATE_PORT             port of the interface of the first vault (default: the app picks a free one)
//   GATE_OWNER_SECONDS    how long the passphrase lasts where the walk waits for its end (default: 6).
//                         Everywhere else it has the app's own value, 600.
//   GATE_RUNS             which runs to walk, for example "A,BEN" (default: A,P,BEN,BPL,C,D)
//   GATE_RUN_DIR          where the vaults and the homes of the run lie (default: .run/ next to this file)
//   GATE_EXPECT_ANSWERS   the state run D must find on this computer, for example "no_engine"
//
// NO MODEL TAKES PART IN THIS WALK. launch_app.py puts two things in the place of the
// product's own, inside the app's process: the program that would run the model is
// tests/reader_stand_in.py, which answers from a table the walk writes; and what the app knows
// about answers on this computer (the engine, the list of measured models, the folder of model
// files, the saved check) is read from a file the walk writes. What is walked is the page, the
// app's routes and the way the app drives that program. Whether a model answers well is not.
//
// The runs, each with a new vault under the checkout:
//   A    English, a file of the owner's: from the first screen to the first answer, with every
//        press counted; the card; then the app started again with a short time for the
//        passphrase: the minutes left, the time over, "Ask", the sheet, the passphrase, the answer.
//   P    the same in Polish with the sample document, and the card in a window 400 px wide.
//   BEN  every state of the stage in English: what keeps the model from answering (nothing
//   BPL  installed, an engine that was not measured or was withdrawn, no file, a wrong file, a
//        folder another account can change, no model that fits, no graphics processor), with
//        the box then showing the passage an app would get; loading and writing; every mark of
//        an answer; an answer that is none; nothing found; "Stop"; the model busy; the model's
//        program ended, too slow, out of memory, a file it refuses; leaving Home; a lock while
//        it writes; too many questions; the card on Settings and the part of "How it works";
//        a model of its own for Polish questions: the swap of the program on a Polish
//        question, the card's foot, and Settings listing each model with its language.
//        BPL is the same walk in Polish.
//   C    a demo: it has no model and says so, and the box works as before.
//   D    this computer as it is, with nothing put in the place of anything: where answers are
//        not ready, the line that says why, and "Ask" shows the passage an app would get.
//
// Every step prints "ok" or "FAIL". Exit status 1 when a step failed, the page logged an error, a
// request failed, or an HTTP error came that no step announced.

'use strict';

const { spawnSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const {
  FRAME,
  WAIT,
  apiGet,
  apiPost,
  check,
  chooseLanguage,
  closePage,
  deadline,
  eventually,
  expectHttp,
  expectOldSessionRefused,
  finish,
  newHome,
  newPage,
  notOfTable,
  note,
  openBrowser,
  openPage,
  pageReachedApp,
  pressCounter,
  readOptions,
  run,
  runDirectory,
  shortDirectory,
  shot,
  startApp,
  started,
  step,
  stopApp,
  textTable,
  textsIn,
  withdraw,
} = require('./common');

const options = readOptions({ ownerSeconds: 6 });
const RUNS = (process.env.GATE_RUNS || 'A,P,BEN,BPL,C,D').toUpperCase().split(/[\s,]+/).filter(Boolean);
/** How long the passphrase lasts wherever the walk does not wait for its end: the app's own value. */
const OWNER_SECONDS = 600;
const PASSPHRASE = 'correct horse battery staple';
/** The one deadline of a question in the runs that wait for it, in place of the app's 120 seconds. */
const ASK_SECONDS = 8;
/** How long the stand-in takes to "load the model" at each of its starts, so that the page is seen saying so. */
const LOAD_SECONDS = 2;
/** The app answers 20 questions a minute. The walk stays under that until the step that is about it. */
const A_MINUTE = { questions: 16, ms: 61000 };

/**
 * What the path may cost a person, counted from the first screen of the page (pairing) to the
 * first answer of the model: "Create my vault", "Choose a file" (or "Use a sample document"),
 * "Ask". The passphrase is typed once on that path, when the vault is made, and is among the
 * fields. Not counted, and not the page's to shorten: installing, the two commands in a
 * terminal, and reading the pairing code there. The walk fails above `limit`.
 */
const COUNT = { designed: 3, limit: 5 };
const TYPED = { own: ['pair-code', 'new-passphrase', 'new-passphrase-again', 'ask-input'], sample: ['pair-code', 'new-passphrase', 'new-passphrase-again'] };
const counted = [];

/** The file of the owner's in run A. */
const FLAT = [
  'Notes about the flat',
  'The monthly rent is 1,180 EUR and is due on the third working day of each month. It is paid by standing order to the cooperative. The deposit was 2,360 EUR and lies in a separate account until the flat is handed back.',
  'The caretaker is reached on weekday mornings. Meter readings are announced a week ahead on the board in the staircase. The laundry room is booked on the list next to its door, and the bicycle space in the yard is for one bicycle.',
  'Quiet hours are from ten in the evening until seven in the morning. Waste is sorted into the bins in the yard. The staircase is kept free of furniture, prams and shoes, and smoking is not allowed in the staircase or in the cellar.',
];

/**
 * What the walk asks, in each language, of the sample document the page offers, and what the
 * stand-in writes for it. A question is found in the table by its whole text. `second` is a
 * document added later, so that passages come from two; `listed` is a text the owner lists for
 * replacement, which stands in the sample.
 */
const ASKED = {
  en: {
    title: 'Sample rental agreement (invented)',
    source: '28 February 2027',
    answer: ['When does the rental agreement end?', 'The rental agreement will end on 28 February 2027.'],
    number: ['How high is the deposit?', 'The deposit is 2,500 EUR.', '2,500'],
    nosource: ['Who is the landlord?', 'Possibly somebody unknown.'],
    quote: ['What are the quiet hours?', 'The paper says "silence throughout every night" about them.'],
    cut: ['Where are bicycles kept?', 'Bicycles are kept in the yard'],
    both: ['Is smoking allowed in the cellar?', 'Smoking is not allowed on the stairs or in the cellar. NOT FOUND'],
    two: ['What is the monthly rent and when is it due?', 'The monthly rent is 950 EUR. It is due on the third working day of each month.'],
    marker: ['Do pets need consent?', 'Pets need the landlord\'s consent in writing.'],
    declined: 'Which colour is the cellar?',
    none: 'zebra giraffe',
    nowords: '?! …',
    long: 'How is the difference settled?',
    die: 'Who pays for heating?',
    slow: 'Is interest paid on the deposit?',
    memory: 'When are the keys handed over?',
    wrongfile: 'What is the notice?',
    second: ['boiler-notes.txt', 'Boiler notes\n\nThe boiler in the cellar was serviced in March. The next service is due in March of next year.\n'],
    several: ['What is in the cellar?', 'The boiler in the cellar was serviced in March.'],
    listed: 'Example Homes Ltd',
    replaced: ['Who is the landlord of the flat?', 'The landlord is Example Homes Ltd.'],
  },
  pl: {
    title: 'Umowa najmu (zmyślony przykład)',
    source: '28 lutego 2027',
    answer: ['Kiedy kończy się umowa najmu?', 'Umowa najmu kończy się 28 lutego 2027.'],
    number: ['Ile wynosi kaucja?', 'Kaucja wynosi 7000 zł.', '7000'],
    nosource: ['Kto jest wynajmujący?', 'Być może ktoś nieznany.'],
    quote: ['Kiedy trwa cisza nocna?', 'W dokumencie stoi "spokój przez całą noc" i tyle.'],
    cut: ['Gdzie stoją rowery?', 'Rowery stoją na podwórzu'],
    both: ['Czy w piwnicy wolno palić?', 'Na klatce schodowej i w piwnicy nie wolno palić. NOT FOUND'],
    two: ['Ile wynosi czynsz i kiedy jest płatny?', 'Czynsz wynosi 2800 zł miesięcznie. Jest płatny do trzeciego dnia roboczego każdego miesiąca.'],
    marker: ['Czy na zwierzęta potrzebna jest zgoda?', 'Na zwierzęta potrzebna jest pisemna zgoda wynajmującego.'],
    declined: 'Jaki kolor ma komórka w piwnicy?',
    none: 'zebra żyrafa',
    nowords: '?! …',
    long: 'Jak rozliczana jest różnica?',
    die: 'Kto płaci za ogrzewanie?',
    slow: 'Czy kaucja jest oprocentowana?',
    memory: 'Co jest przed wydaniem kluczy?',
    wrongfile: 'Jaki jest okres wypowiedzenia?',
    second: ['notatki-o-kotle.txt', 'Notatki o kotle\n\nKocioł w piwnicy przeglądano w marcu. Następny przegląd wypada w marcu przyszłego roku.\n'],
    several: ['Co stoi w piwnicy?', 'Kocioł w piwnicy przeglądano w marcu.'],
    listed: 'Przykładowe Domy',
    replaced: ['Kim jest wynajmujący mieszkania?', 'Wynajmujący to spółka Przykładowe Domy.'],
  },
};

/** The table of the stand-in for one language: what it writes for each question, and how it misbehaves for some. */
function tableFor(code, loadSeconds = LOAD_SECONDS) {
  const asked = ASKED[code];
  const answers = {};
  for (const name of ['answer', 'number', 'nosource', 'quote', 'both', 'two', 'several', 'replaced']) answers[asked[name][0]] = { text: asked[name][1] };
  answers[asked.cut[0]] = { text: asked.cut[1], cut: true };
  answers[asked.marker[0]] = { text: asked.marker[1], marker_in_text: true };
  answers[asked.declined] = { text: 'NOT FOUND' };
  answers[asked.long] = { text: asked.answer[1], seconds: 60 };
  answers[asked.die] = { behaviour: { die_after_request: true } };
  answers[asked.slow] = { behaviour: { never_answer: true } };
  answers[asked.memory] = { behaviour: { refuse_with: 'out_of_memory' } };
  answers[asked.wrongfile] = { behaviour: { refuse_with: 'bad_file' } };
  return { behaviour: { load: { sleep: loadSeconds } }, answers };
}

/** The line above the box for each state in which the model answers nothing, and whether a command stands under it. */
const NOT_READY = {
  no_engine: ['answers.result.none', true],
  engine_not_measured: ['answers.result.engine', true],
  engine_withdrawn: ['answers.result.withdrawn', true],
  no_file: ['answers.status.nofile', true],
  wrong_file: ['answers.status.wrongfile', true],
  unsafe_folder: ['answers.result.unsafe', true],
  no_fit: ['answers.status.nofit', false],
  demo: ['answers.status.demo', false],
};
const MARK = { number: 'answer.result.number', nosource: 'answer.result.nosource', quote: 'answer.result.quote', cut: 'answer.result.cut', both: 'answer.result.both', two: 'answer.result.two', several: 'answer.result.several', marker: 'answer.result.marker' };

const trimmed = (text) => String(text || '').replace(/\s+/g, ' ').trim();

/** The row of the list offered for Polish questions only, which the walk gives Polish questions of their own model. */
const POLISH_ROW = 'bielik-minitron-7b-v3.0-instruct.q4_k_m';

/** The run that was begun last. */
let lastWalk = null;

/**
 * One vault, one app, one page. With `answers` the app is started with the stand-in and with
 * made-up facts: `answers.facts` is what the facts file holds first, `answers.table` the table.
 */
async function begin(browser, name, { args = [], ownerSeconds = OWNER_SECONDS, answers = null, askSeconds = null, vault = true } = {}) {
  if (lastWalk) {
    if (!lastWalk.page.isClosed()) await closePage(lastWalk.page).catch(() => {});
    await stopApp(lastWalk.app, 'SIGINT');
  }
  const folder = runDirectory();
  const walk = { name, store: path.join(folder, name), home: newHome(), base: '', product: '', code: '', ownerSeconds, args: vault ? ['--store', path.join(folder, name), ...args] : args, env: {}, tables: {} };
  lastWalk = walk;
  if (answers) {
    walk.factsFile = path.join(folder, `${name}-facts.json`);
    walk.tableFile = path.join(folder, `${name}-table.json`);
    // What stands where the model's file would: the stand-in opens no file, the app looks at its size and time.
    walk.modelFile = path.join(folder, `${name}-model.bin`);
    fs.writeFileSync(walk.modelFile, 'no model');
    fs.writeFileSync(walk.tableFile, JSON.stringify(answers.table));
    walk.env = { GATE_READER_TABLE: walk.tableFile, GATE_ANSWER_FACTS: walk.factsFile };
    if (askSeconds) walk.env.GATE_ANSWER_SECONDS = String(askSeconds);
    setFacts(walk, answers.facts);
  }
  walk.app = startApp(options, { args: walk.args, ownerSeconds, home: walk.home, env: walk.env });
  pageReachedApp();
  const page = await newPage(browser, options);
  walk.page = page;
  walk.counter = await pressCounter(page);
  walk.sent = [];
  walk.elsewhere = [];
  walk.questions = [];
  /** The page's questions "is the answer written?" that have no answer yet. */
  walk.polls = new Set();
  const answered = (request) => walk.polls.delete(request);
  page.on('requestfinished', answered);
  page.on('requestfailed', answered);
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/api/ask/result') walk.polls.add(request);
    walk.sent.push(`${request.method()} ${url.pathname}`);
    if (/^https?:$/.test(url.protocol) && walk.base && url.origin !== new URL(walk.base).origin) walk.elsewhere.push(`${request.method()} ${url.origin}${url.pathname}`);
  });
  walk.state = () => apiGet(page, walk.base, '/api/state');
  walk.post = (pathname, body) => apiPost(page, walk.base, pathname, body);
  walk.count = (selector) => page.locator(selector).count();
  walk.text = async (selector) => trimmed(await page.locator(selector).first().textContent({ timeout: WAIT }));
  walk.picture = async (shotName, how) => {
    await eventually(async () => (await walk.count('#toasts .toast')) === 0, WAIT).catch(() => {});
    await page.mouse.move(0, 0);
    await shot(page, shotName, how);
  };
  return walk;
}

/** Write the facts the app reads at its next look. Written beside and moved into place, so that the app never reads half a file. */
function setFacts(walk, facts) {
  walk.facts = { file: walk.modelFile, ...facts };
  fs.writeFileSync(`${walk.factsFile}.new`, JSON.stringify(walk.facts));
  fs.renameSync(`${walk.factsFile}.new`, walk.factsFile);
}

/** The processes of the stand-in that this run's app started and that still live, as the system lists them. */
function standIns(walk) {
  const listed = spawnSync('ps', ['-A', '-ww', '-o', 'pid=,args='], { encoding: 'utf8' });
  check(listed.status === 0, `ps could not be asked: ${listed.stderr}`);
  return listed.stdout.split('\n').filter((line) => line.includes('reader_stand_in.py') && line.includes(walk.tableFile)).map((line) => Number(line.trim().split(/\s+/)[0]));
}

/**
 * A question of the page that was on its way when the walk stopped the model is answered with
 * `status`, and that is no finding. Announce it before the stop; `over()` waits until every such
 * question has its answer and takes the announcement back, so that one that comes later is a finding.
 */
function onItsWay(walk, status, pathname = '/api/ask/result') {
  const announced = expectHttp(status, pathname, { times: 3, optional: true });
  return async () => {
    await eventually(() => walk.polls.size === 0, WAIT, 'a question of the page for its answer was never answered');
    await walk.page.title();
    withdraw(announced);
  };
}

function noStandIn(walk, when) {
  return eventually(() => standIns(walk).length === 0, WAIT, `${when} a process of the stand-in still runs`);
}

/** Wait for the app and open its page on the first screen: the one that asks for the pairing code. */
async function open(walk) {
  const lines = await started(walk.app);
  walk.base = walk.app.url;
  const found = /^pairing code: ([A-Z0-9]{4}-[A-Z0-9]{4})\s/.exec(lines[3]);
  check(found, `pairing line: ${lines[3]}`);
  walk.code = found[1];
  await walk.page.goto(walk.base);
  await walk.page.locator('#pair-code').waitFor({ state: 'visible', timeout: WAIT });
  await readTables(walk);
}

async function readTables(walk) {
  walk.product = await walk.page.locator('meta[name="application-name"]').getAttribute('content');
  walk.tables = { en: await textTable(walk.page, walk.base, 'en'), pl: await textTable(walk.page, walk.base, 'pl') };
}

/** Type the pairing code (the eighth character sends it), the new passphrase twice, and press "Create my vault". */
async function create(walk) {
  const page = walk.page;
  await page.fill('#pair-code', walk.code);
  await page.locator('#new-passphrase').waitFor({ state: 'visible', timeout: WAIT });
  await page.fill('#new-passphrase', PASSPHRASE);
  await page.fill('#new-passphrase-again', PASSPHRASE);
  await page.locator('.gate-card button[type="submit"]').click();
  await page.locator('#first-title').waitFor({ state: 'visible', timeout: WAIT });
}

/** Type the passphrase on the locked screen, press "Unlock" and wait for Home. */
async function unlock(walk) {
  const page = walk.page;
  await page.locator('#unlock-passphrase').waitFor({ state: 'visible', timeout: WAIT });
  await page.fill('#unlock-passphrase', PASSPHRASE);
  await page.locator('.gate-card button[type="submit"]').click();
  await page.locator('#home-title').waitFor({ state: 'attached', timeout: WAIT });
}

/** Stop the app with Ctrl-C and start it again on the same port with another time for the passphrase; pair anew. */
async function restart(walk, ownerSeconds) {
  const page = walk.page;
  const exit = await stopApp(walk.app, 'SIGINT');
  check(exit && exit.code === 0, `the app ended with ${JSON.stringify(exit)}`);
  check(walk.app.err === '', `standard error: ${walk.app.err}`);
  walk.ownerSeconds = ownerSeconds;
  const announced = expectOldSessionRefused();
  try {
    walk.app = startApp(options, { args: walk.args, ownerSeconds, port: new URL(walk.base).port, home: walk.home, env: walk.env });
    const lines = await started(walk.app);
    check(walk.app.url === walk.base, `the app came back at ${walk.app.url}, not at ${walk.base}`);
    walk.code = /^pairing code: (\S+)\s/.exec(lines[3])[1];
    await page.locator('#pair-code').waitFor({ state: 'visible', timeout: 40000 });
    pageReachedApp();
    await page.fill('#pair-code', walk.code);
    await page.locator('#unlock-passphrase').waitFor({ state: 'visible', timeout: WAIT });
  } finally {
    withdraw(announced);
  }
}

/** A text of the table of `code` with its places filled; a plural value by the form of `values.n`. */
function worded(walk, code, key, values = {}) {
  let text = walk.tables[code][key];
  check(text !== undefined, `the table has no text ${key}`);
  if (typeof text !== 'string') text = text[new Intl.PluralRules(code).select(values.n)] || text.other;
  const all = { product: walk.product, ...values };
  return text.replace(/\{([a-z]+)\}/g, (whole, name) => (Object.prototype.hasOwnProperty.call(all, name) ? String(all[name]) : whole));
}

/** A pattern for the text of `key` with anything in the places the walk gave no value for. */
function pattern(walk, code, key, values = {}) {
  const escaped = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const one = walk.tables[code][key];
  check(one !== undefined, `the table has no text ${key}`);
  const forms = typeof one === 'string' ? [one] : Object.values(one);
  const all = { product: walk.product, ...values };
  const filled = (text) => text.replace(/\{([a-z]+)\}/g, (whole, name) => (Object.prototype.hasOwnProperty.call(all, name) ? String(all[name]) : whole));
  return new RegExp(`^(?:${forms.map((text) => trimmed(filled(text)).split(/\{[a-z]+\}/).map(escaped).join('.+?')).join('|')})$`);
}

/** Wait until the element says the text of `key` in the language `code`: with `values` in its places, and anything in the others. */
async function saysKey(walk, selector, code, key, values = {}) {
  const wanted = pattern(walk, code, key, values);
  await eventually(async () => {
    const read = trimmed(await walk.page.locator(selector).first().textContent({ timeout: 2000 }));
    check(wanted.test(read), `${selector} does not say the text of ${key} (${code}): ${read}`);
    // A place that was given nothing shows as a dash or as its own name: neither is a value.
    check(!/\{[a-z]+\}|⟦|undefined|null|NaN/.test(read), `${selector} shows a place without its value: ${read}`);
    return true;
  });
}

/** Everything that can be read inside `selector` is a text of the table of `code`, or one of `names`. `skip`: elements that hold data. */
async function onlyTheTable(walk, selector, code, names = [], skip = 'pre, q, dd, #answer-text, .answer-reader') {
  const texts = await textsIn(walk.page, selector, skip);
  const odd = notOfTable(texts, walk.tables[code], [walk.product, /^[\d\s.,:–]+$/, ...names]);
  check(odd.length === 0, `in ${code}, ${selector} shows what is no text of the table: ${JSON.stringify(odd)}`);
  check(texts.length > 0, `${selector} shows no text at all`);
}

/** Before a question that the app counts: wait where the walk would otherwise reach the app's limit of a minute. */
async function paced(walk) {
  await eventually(() => walk.questions.filter((at) => Date.now() - at < A_MINUTE.ms).length < A_MINUTE.questions, A_MINUTE.ms + WAIT, 'the minute of the questions did not pass');
  walk.questions.push(Date.now());
}

/** Type a question into the box (or take what it holds) and press "Ask". */
async function press(walk, question) {
  await paced(walk);
  if (question !== null) await walk.page.fill('#ask-input', question);
  await walk.page.locator('#ask-button').click();
}

/** Ask, and wait until the box has an answer of the model, a line in its place, or an error, and nothing is under way. */
async function ask(walk, question, wait = WAIT) {
  const page = walk.page;
  await press(walk, question);
  await eventually(async () => (await walk.count('#answer, #answer-said, #ask-error, #trial, #trial-none')) > 0 && (await walk.count('#ask-working')) === 0 && !(await page.locator('#ask-button').getAttribute('aria-busy')), wait, 'the box did not answer');
}

/** Ask, and wait for the card of the model's answer. */
async function askForCard(walk, question) {
  await ask(walk, question);
  check((await walk.count('#answer')) === 1, `no answer card came: ${await walk.text('#main')}`.slice(0, 400));
}

/** Answer the trial card with "Don't release", which sends nothing, and press "Ask something else". */
async function putTrialAway(walk) {
  await walk.page.locator('#trial-no').click();
  await walk.page.locator('#trial-again').click();
  await eventually(async () => (await walk.count('#trial')) === 0, WAIT, 'the trial card stays');
}

function leftNothingBehind(walk) {
  return (async () => {
    check(walk.elsewhere.length === 0, `the page asked other addresses than the app's: ${walk.elsewhere.join(', ')}`);
    const kept = await walk.page.evaluate(() => ({ lasting: Object.keys(window.localStorage), session: Object.keys(window.sessionStorage), cookie: document.cookie }));
    check(kept.lasting.length === 0 && kept.cookie === '' && kept.session.length <= 1, `the page keeps in the browser: ${JSON.stringify(kept)}`);
    check((await walk.page.context().cookies()).length === 0, 'the browser was given a cookie');
  })();
}

/** The last step of every run. */
async function closing(walk) {
  await step(`${walk.name}: the page asked no address but the app's and keeps nothing in the browser but its session; the app quits with status 0 and an empty standard error, and no process of the stand-in is left`, async () => {
    await leftNothingBehind(walk);
    await closePage(walk.page);
    const exit = await stopApp(walk.app, 'SIGINT');
    check(exit && exit.code === 0, `exit: ${JSON.stringify(exit)}`);
    check(walk.app.err === '', `standard error: ${walk.app.err}`);
    if (walk.tableFile) await noStandIn(walk, 'after the app has quit');
  });
}

function judge(walk, what) {
  const { presses, typed, dialogs } = walk.counter;
  console.log(`count ${walk.name}, ${what}: ${presses.length} presses, ${typed.length} fields typed into (the passphrase twice among them), ${dialogs} file dialog(s), from the first screen of the page`);
  presses.forEach((one, index) => console.log(`      ${index + 1}. ${one}`));
  counted.push({ run: walk.name, what, presses: presses.length, typed: typed.length, dialogs });
  check(presses.length <= COUNT.limit, `${what} took ${presses.length} presses, more than ${COUNT.limit}: ${presses.join(' | ')}`);
  if (presses.length !== COUNT.designed) note(`run ${walk.name}: ${what} took ${presses.length} presses, where the walk was written for ${COUNT.designed}: ${presses.join(' | ')}`);
}

/** What the card of an ordinary answer shows, top to bottom, in the language `code`. */
async function readCard(walk, code, asked, { checked = false } = {}) {
  const page = walk.page;
  const reader = (await walk.state()).answers.reader;
  await saysKey(walk, '#answer .chip', code, 'answer.chip');
  await saysKey(walk, '#answer-source .answer-label', code, 'answer.label.source', { title: asked.title });
  // The sentence of the document, in the quotation marks the browser draws: the element holds the bare sentence.
  const sentence = await walk.text('#answer-source q');
  check(sentence.includes(asked.source) && sentence.length <= 300, `the source sentence is "${sentence}"`);
  await saysKey(walk, '#answer-say-3', code, 'answer.say.3.source');
  check((await walk.text('#answer-text')) === asked.answer[1], `the model's words are shown as "${await walk.text('#answer-text')}"`);
  check((await walk.count('#answer-marks')) === 0, `an answer without a mark shows: ${await walk.text('#answer')}`);
  await saysKey(walk, '#answer-say-1', code, 'answer.say.1');
  await saysKey(walk, '#answer-say-2', code, 'answer.say.2');
  // The document's sentence stands above the model's words, and the three sentences in their order.
  const order = await page.evaluate(() => ['answer-source', 'answer-text', 'answer-say-1', 'answer-say-2', 'answer-foot'].map((id) => Math.round(document.getElementById(id).getBoundingClientRect().top)));
  check(order.every((top, index) => index === 0 || top > order[index - 1]), `the parts of the card stand at ${JSON.stringify(order)}`);
  check((await walk.text('#answer-foot .answer-reader')) === reader.name, `the foot names "${await walk.text('#answer-foot .answer-reader')}", not ${reader.name}`);
  await saysKey(walk, '#answer-foot span:last-child', code, checked ? 'answer.status.checked' : 'answer.status.unchecked');
  // No button of the card is filled, and nothing on it is a tick or green.
  check((await walk.count('#answer .btn-primary')) === 0, 'a button of the answer card is filled');
  check((await walk.count('#answer .chip-green, #answer .is-done, #answer svg')) === 0, 'the answer card carries a mark');
  await onlyTheTable(walk, '#answer', code, [reader.name]);
}

// =====================================================================================
// Runs A and P: the count, the card, and the passphrase asked for again
// =====================================================================================

async function countRun(browser, name, code, files) {
  const sample = code === 'pl';
  const asked = sample ? ASKED.pl : { title: 'flat-notes', source: 'The monthly rent is 1,180 EUR', answer: ['What is the monthly rent?', 'The monthly rent is 1,180 EUR and is due on the third working day of each month.'] };
  const table = sample ? tableFor('pl', 1) : { behaviour: { load: { sleep: 1 } }, answers: { [asked.answer[0]]: { text: asked.answer[1] } } };
  const walk = await begin(browser, name, { answers: { facts: { state: 'ready' }, table } });
  const page = walk.page;

  await step(`${name}: from the first screen to the first answer of the model, ${sample ? 'in Polish with the sample document' : 'with a file of the owner\'s'}: the pairing code, the passphrase twice, "Create my vault", ${sample ? '"Use a sample document"' : '"Choose a file", the question'}, "Ask"`, async () => {
    await open(walk);
    await walk.counter.start();
    if (sample) await walk.counter.aside(() => chooseLanguage(page, '.gate-lang', 'pl'));
    await create(walk);
    check((await walk.count('#answers')) === 0, `with answers ready a line stands above the box: ${await walk.text('#main')}`.slice(0, 300));
    if (sample) {
      await page.locator('#first-sample').click();
      await page.locator('#first-sample-said').waitFor({ state: 'visible', timeout: WAIT });
    } else {
      const chooser = page.waitForEvent('filechooser', { timeout: WAIT });
      await page.locator('#first-add label.file-button').click();
      await (await chooser).setFiles([files.flat]);
      await page.locator('#first-sealed').waitFor({ state: 'visible', timeout: WAIT });
    }
    // The empty box says what a press brings.
    check((await page.locator('#ask-input').getAttribute('placeholder')) === worded(walk, code, 'ask.label.input'), 'the empty box does not say "Your question"');
    await press(walk, sample ? null : asked.answer[0]);
    await page.locator('#answer').waitFor({ state: 'visible', timeout: WAIT });
    await walk.counter.stop();
    judge(walk, `to the first answer, ${sample ? 'with the sample document' : 'with a file of the owner\'s'}`);
    const typed = sample ? TYPED.sample : TYPED.own;
    check(JSON.stringify(walk.counter.typed) === JSON.stringify(typed) && walk.counter.dialogs === (sample ? 0 : 1), `fields ${JSON.stringify(walk.counter.typed)}, dialogs ${walk.counter.dialogs}`);
    check(walk.sent.includes('POST /api/ask') && !walk.sent.includes('POST /api/try'), 'the question did not go to the model alone');
  });

  await step(`${name}: the card: the document's sentence first, the model's words under it, that a model wrote this and can be wrong, that nothing was sent or recorded, no filled button, the model's name and "not yet checked"; the passages open in place`, async () => {
    await readCard(walk, code, asked);
    const state = await walk.state();
    check(state.trial.questions === 1, `the app counts ${state.trial.questions} questions`);
    await saysKey(walk, '#ask-count', code, 'ask.status.count', { n: 1 });
    await saysKey(walk, '#ask-left', code, 'answer.status.left', { n: 10 });
    await walk.picture(`a${sample ? '02-home-answer-polish' : '01-home-answer'}`, { whole: true });
    const button = page.locator('#answer-passages-button');
    const shown = trimmed(await button.textContent());
    check(pattern(walk, code, 'answer.button.passages').test(shown), `the button says "${shown}"`);
    const said = Number(/\d+/.exec(shown)[0]);
    await button.click();
    await page.locator('#answer-passages').waitFor({ state: 'visible', timeout: WAIT });
    const bodies = await page.locator('#answer-passages pre').allTextContents();
    check(bodies.length === said && bodies.length >= 1 && bodies.length <= 3, `the button names ${said} passages and ${bodies.length} are shown`);
    const sentence = await walk.text('#answer-source q');
    check(bodies.some((body) => trimmed(body).includes(sentence)), 'no passage that is shown holds the source sentence');
    await onlyTheTable(walk, '#answer', code, [(await walk.state()).answers.reader.name]);
    await walk.picture(`a${sample ? '04-home-answer-passages-polish' : '03-home-answer-passages'}`, { whole: true });
    if (sample) {
      const size = page.viewportSize();
      await page.setViewportSize({ width: 400, height: 800 });
      const measured = await page.evaluate(() => ({ wide: document.documentElement.scrollWidth, window: window.innerWidth }));
      check(measured.wide <= measured.window, `at 400 px Home with the card is ${measured.wide} px wide`);
      await walk.picture('a05-400-home-answer-polish', { whole: true });
      await page.setViewportSize(size);
    }
    await button.click();
    await eventually(async () => (await walk.count('#answer-passages')) === 0, WAIT, 'the passages stay open');
  });

  await step(`${name}: with ${options.ownerSeconds} seconds for the passphrase: the box says how long questions are still answered, then that the passphrase is needed; "Ask" opens the sheet, and with the passphrase typed the same question is answered`, async () => {
    await restart(walk, options.ownerSeconds);
    const began = Date.now();
    await unlock(walk);
    await saysKey(walk, '#ask-left', code, 'answer.status.left', { n: 1 });
    await eventually(() => Date.now() - began > options.ownerSeconds * 1000 + 500, options.ownerSeconds * 1000 + WAIT);
    await saysKey(walk, '#ask-left', code, 'answer.label.expired');
    await onlyTheTable(walk, '#ask-left', code);
    const before = (await walk.state()).trial.since_start;
    const refused = expectHttp(403, '/api/ask');
    await press(walk, asked.answer[0]);
    await page.locator('dialog[open] #reauth-passphrase').waitFor({ state: 'visible', timeout: WAIT });
    check(refused.left === 0, 'the sheet opened without the app asking for the passphrase');
    await saysKey(walk, 'dialog[open] h2', code, 'reauth.title');
    check((await walk.count('#answer')) === 0 && (await walk.state()).trial.since_start === before, 'a question was answered or counted without the passphrase');
    await walk.picture(`a${sample ? '07-passphrase-again-polish' : '06-passphrase-again'}`);
    await page.locator('dialog[open] #reauth-passphrase').fill(PASSPHRASE);
    await page.locator('dialog[open] #reauth-passphrase').press('Enter');
    await page.locator('#answer').waitFor({ state: 'visible', timeout: WAIT });
    check((await walk.text('#answer-text')) === asked.answer[1], 'after the passphrase another answer came');
    await saysKey(walk, '#ask-left', code, 'answer.status.left', { n: 1 });
    check((await walk.state()).trial.since_start === before + 1, 'the question was not counted once');
  });

  await closing(walk);
}

// =====================================================================================
// Runs BEN and BPL: every state of the stage
// =====================================================================================

async function statesRun(browser, name, code) {
  const asked = ASKED[code];
  const walk = await begin(browser, name, { answers: { facts: { state: 'no_engine' }, table: tableFor(code) }, askSeconds: ASK_SECONDS });
  const page = walk.page;
  const said = (key, values) => saysKey(walk, '#answer-said', code, key, values);
  /** Ask a question for which the model writes no answer, and read the line that stands in the card's place. */
  const askForLine = async (question, key, wait = WAIT) => {
    await ask(walk, question, wait);
    check((await walk.count('#answer')) === 0, `a card came for "${question}"`);
    await said(key);
    await onlyTheTable(walk, '#answer-said', code);
  };
  const ready = async (facts = {}) => {
    setFacts(walk, { state: 'ready', ...facts });
    await eventually(async () => (await walk.state()).answers.state === 'ready', WAIT, 'the app does not say that answers are ready');
  };

  await step(`${name}: with nothing installed a new Home says so above the box, with the command under "Run in Terminal"; "Ask" shows the passage an app would get, and the app refuses a question to the model with the state's word`, async () => {
    await open(walk);
    if (code === 'pl') await chooseLanguage(page, '.gate-lang', 'pl');
    await create(walk);
    await saysKey(walk, '#answers-line', code, 'answers.result.none');
    await saysKey(walk, '#answers .answers-run-label', code, 'answers.label.terminal');
    check((await walk.text('#answers pre')) === 'wdva gate setup', `the command is "${await walk.text('#answers pre')}"`);
    if (code === 'en') await walk.picture('a10-home-new-not-installed', { whole: true });
    await page.locator('#first-sample').click();
    await page.locator('#first-sample-said').waitFor({ state: 'visible', timeout: WAIT });
    check((await page.locator('#ask-input').getAttribute('placeholder')) === worded(walk, code, 'ask.placeholder'), 'the empty box does not say what it shows without a model');
    await ask(walk, null);
    await page.locator('#trial').waitFor({ state: 'visible', timeout: WAIT });
    check(walk.sent.includes('POST /api/try') && !walk.sent.includes('POST /api/ask'), `the page sent ${walk.sent.filter((one) => /ask|try/.test(one)).join(', ')}`);
    await onlyTheTable(walk, '#answers', code);
    if (code === 'en') await walk.picture('a11-home-trial-not-installed', { whole: true });
    const refusal = await walk.post('/api/ask', { question: asked.answer[0] }).then(() => 'answered', (error) => error.message);
    check(/answered 409/.test(refusal) && /"code":\s*"answers_not_ready"/.test(refusal) && /"reason":\s*"no_engine"/.test(refusal), `a question to the model was answered with: ${refusal}`);
    await putTrialAway(walk);
  });

  await step(`${name}: the other states in which the model answers nothing, each with its own line: an engine that was not measured, a withdrawn one, no model file (with its size), a file that is not the measured one, a folder another account can change (each with the command), no model that fits (with this computer's memory, without a command)`, async () => {
    for (const state of ['engine_not_measured', 'engine_withdrawn', 'no_file', 'wrong_file', 'unsafe_folder', 'no_fit']) {
      const [key, command] = NOT_READY[state];
      setFacts(walk, { state, memory_bytes: 8 * 1024 ** 3 });
      await saysKey(walk, '#answers-line', code, key);
      const line = await walk.text('#answers-line');
      if (state === 'no_file') check(/\d[.,]\d GB/.test(line), `the size of the file is said as: ${line}`);
      if (state === 'no_fit') check(/\(8([.,]0)? GB\)/.test(line), `this computer's memory is said as: ${line}`);
      await eventually(async () => (await walk.count('#answers pre')) === (command ? 1 : 0), WAIT, `in the state ${state} the command is ${command ? 'missing' : 'shown'}`);
      if (command) check((await walk.text('#answers pre')) === 'wdva gate setup', `the command is "${await walk.text('#answers pre')}"`);
      await onlyTheTable(walk, '#answers', code);
      check((await walk.state()).answers.state === state, 'the app says another state than the page shows');
      if (code === 'en' || state === 'no_file') await walk.picture(`a12-state-${state}${code === 'pl' ? '-polish' : ''}`);
    }
    // In such a state Settings says the same line with the same command, and none of the model's facts.
    setFacts(walk, { state: 'no_file' });
    await openPage(page, 'settings');
    await saysKey(walk, '#setting-answers', code, 'settings.answers.title');
    await saysKey(walk, '#settings-answers-line', code, 'answers.status.nofile');
    check((await walk.text('#settings-answers pre')) === 'wdva gate setup', 'Settings shows another command');
    check((await walk.count('#settings-answers-file, #settings-answers-counts, .answers-facts')) === 0, 'Settings names a model that does not answer');
    await openPage(page, 'home');
  });

  await step(`${name}: ready without the graphics processor: one line above the box and no command, and questions are answered; ready with it: no line`, async () => {
    await ready({ gpu: false });
    await saysKey(walk, '#answers-line', code, 'answers.status.nogpu');
    check((await walk.count('#answers pre')) === 0, 'a command stands under the line about the graphics processor');
    await onlyTheTable(walk, '#answers', code);
    await walk.picture(`a13-state-nogpu${code === 'pl' ? '-polish' : ''}`);
    await ready({ gpu: true });
    await eventually(async () => (await walk.count('#answers')) === 0, WAIT, 'a line stays above the box although answers are ready');
  });

  await step(`${name}: a first question: "Loading the model…" and then "Writing the answer… N s", each with "Stop"; then the card, which says that this was not yet checked on this computer`, async () => {
    await press(walk, asked.answer[0]);
    await saysKey(walk, '#ask-working', code, 'answer.status.loading');
    await saysKey(walk, '#ask-stop', code, 'answer.button.stop');
    check((await walk.count('#ask-left')) === 0, 'the minutes left are shown while the model works');
    await page.locator('#answer').waitFor({ state: 'visible', timeout: WAIT });
    check((await walk.count('#ask-working')) === 0, 'the line of the work stays under the card');
    await readCard(walk, code, asked);
    check(standIns(walk).length === 1, `${standIns(walk).length} processes of the stand-in run after an answer`);
    // A second question goes to the program that is loaded: it never says "Loading".
    const seen = new Set();
    const watching = setInterval(() => page.locator('#ask-working').textContent({ timeout: 500 }).then((text) => seen.add(trimmed(text)), () => {}), 50);
    await press(walk, asked.long);
    await saysKey(walk, '#ask-working', code, 'answer.status.writing');
    await onlyTheTable(walk, '.asker-working', code);
    clearInterval(watching);
    check(!seen.has(worded(walk, code, 'answer.status.loading')), 'a question to a loaded model said "Loading the model…"');
    if (code === 'en') await walk.picture('a14-writing');
  });

  await step(`${name}: "Stop" while it writes: the box says that it was stopped and nothing was kept, the model's program is gone, and the next question starts a new one`, async () => {
    const over = onItsWay(walk, 404);
    await page.locator('#ask-stop').click();
    await said('answer.result.byyou');
    await onlyTheTable(walk, '#answer-said', code);
    check((await walk.count('#answer, #ask-working')) === 0, 'a card or the line of the work stays after "Stop"');
    await noStandIn(walk, 'after "Stop"');
    await over();
    check(walk.sent.includes('POST /api/ask/stop'), 'the page did not tell the app to stop');
  });

  await step(`${name}: checked on this computer: the card's foot says on which day and with what result, and without the graphics processor the line above the box stays`, async () => {
    await ready({ gpu: false, checked: { date: '2026-11-20T10:00:00Z', same: 29, n: 30, seconds: 15.7 } });
    await askForCard(walk, asked.answer[0]);
    await readCard(walk, code, asked, { checked: true });
    const foot = await walk.text('#answer-foot');
    check(foot.includes('29') && foot.includes('30') && /15[.,]7/.test(foot) && /20/.test(foot), `the foot says: ${foot}`);
    await saysKey(walk, '#answers-line', code, 'answers.status.nogpu');
    await walk.picture(`a15-answer-checked${code === 'pl' ? '-polish' : ''}`, { whole: true });
  });

  await step(`${name}: Settings, the card "Answers": the model, its maker and licence, whose file it is, the counts of the test, the day of the check or "not yet checked" with its command, the graphics processor, and whether the model's program may write files`, async () => {
    await openPage(page, 'settings');
    const reader = (await walk.state()).answers.reader;
    const facts = (await page.locator('#main .answers-facts dd').allTextContents()).map(trimmed);
    // One model answers questions in both languages here, and the card says so.
    check(JSON.stringify(reader.languages) === JSON.stringify(['en', 'pl']), `the model answers ${JSON.stringify(reader.languages)}`);
    check(JSON.stringify(facts) === JSON.stringify([reader.name, worded(walk, code, 'settings.answers.label.lang.both'), reader.maker, reader.licence]), `the card names ${JSON.stringify(facts)}`);
    await saysKey(walk, '#settings-answers-file', code, reader.own_file ? 'settings.answers.status.file.maker' : 'settings.answers.status.file.third', { bits: reader.bits });
    await saysKey(walk, '#settings-answers-counts', code, 'settings.answers.status.counts', { right: reader.counts.right });
    await saysKey(walk, '#settings-answers-checked', code, 'settings.answers.status.checked');
    check((await walk.count('#settings-answers-check-copy')) === 0, 'the command of the check is shown although the check passed');
    await saysKey(walk, '#settings-answers-line', code, 'answers.status.nogpu');
    await saysKey(walk, '#settings-answers-limit', code, 'settings.answers.status.limit.on');
    const card = '#main section[aria-labelledby="setting-answers"]';
    await onlyTheTable(walk, card, code);
    await page.locator(card).scrollIntoViewIfNeeded();
    await walk.picture(`a16-settings-answers${code === 'pl' ? '-polish' : ''}`, { whole: true });
    await ready({ file_limit: false, row: 'gemma-4-e4b-it.q4_0' });
    await saysKey(walk, '#settings-answers-checked', code, 'answer.status.unchecked');
    check((await walk.text(`${card} .answers-lines pre`)) === 'wdva gate check', 'the command of the check is not shown');
    await saysKey(walk, '#settings-answers-limit', code, 'settings.answers.status.limit.off');
    await saysKey(walk, '#settings-answers-file', code, 'settings.answers.status.file.maker');
    check((await walk.count('#settings-answers-line')) === 0, 'the line about the graphics processor stays');
    await onlyTheTable(walk, card, code);
    await ready();
    // "How it works" has the part about answers, with the counts of the model that answers.
    await page.locator('#settings-how').click();
    await saysKey(walk, '#how-answers-title', code, 'how.answers.title');
    const how = await textsIn(page, '#main');
    for (const key of ['how.answers.1', 'how.answers.2', 'how.answers.3', 'how.answers.7', 'how.answers.9']) check(how.some((text) => pattern(walk, code, key).test(text)), `"How it works" does not say ${key}`);
    check(!how.some((text) => /\{[a-z]+\}/.test(text)), `"How it works" shows a place without its value: ${how.filter((text) => /\{[a-z]+\}/.test(text))}`);
    if (code === 'en') await walk.picture('a17-how-answers', { whole: true });
    await openPage(page, 'home');
  });

  await step(`${name}: a model of its own for Polish questions: a Polish question ends the loaded program and starts the other, "Loading the model…" as for a first question, one program at a time; the card's foot names the model that answered; Settings lists each model with the language of its questions`, async () => {
    await ready({ polish_row: POLISH_ROW, polish_checked: null, polish_file_limit: true });
    const block = (await walk.state()).answers;
    check(block.readers.length === 2 && block.readers[1].id === POLISH_ROW, `the app lists ${JSON.stringify(block.readers.map((one) => one.id))}`);
    const [english, polish] = block.readers;
    // The question of this run's language goes to its model; the box says it loads when that is another than the one loaded.
    const wanted = code === 'pl' ? polish : english;
    const before = standIns(walk);
    const seen = new Set();
    const watching = setInterval(() => page.locator('#ask-working').textContent({ timeout: 500 }).then((text) => seen.add(trimmed(text)), () => {}), 50);
    await askForCard(walk, asked.answer[0]);
    clearInterval(watching);
    check((await walk.text('#answer-foot .answer-reader')) === wanted.name, `the foot names "${await walk.text('#answer-foot .answer-reader')}", not ${wanted.name}`);
    await onlyTheTable(walk, '#answer', code, [wanted.name]);
    const after = standIns(walk);
    check(after.length === 1, `${after.length} processes of the stand-in run after the answer`);
    if (code === 'pl') {
      check(seen.has(worded(walk, code, 'answer.status.loading')), 'a question for the other model did not say "Loading the model…"');
      check(before.length === 0 || !before.includes(after[0]), 'the program of the other model was kept');
      await walk.picture('a18-answer-polish-model', { whole: true });
    } else {
      check(!seen.has(worded(walk, code, 'answer.status.loading')), 'a question for the loaded model said "Loading the model…"');
    }
    await openPage(page, 'settings');
    const card = '#main section[aria-labelledby="setting-answers"]';
    const first = (await page.locator('#settings-answers-model dd').allTextContents()).map(trimmed);
    const second = (await page.locator('#settings-answers-model-2 dd').allTextContents()).map(trimmed);
    check(JSON.stringify(first) === JSON.stringify([english.name, worded(walk, code, 'settings.answers.label.lang.en'), english.maker, english.licence]), `the first model is listed as ${JSON.stringify(first)}`);
    check(JSON.stringify(second) === JSON.stringify([polish.name, worded(walk, code, 'settings.answers.label.lang.pl'), polish.maker, polish.licence]), `the second model is listed as ${JSON.stringify(second)}`);
    await saysKey(walk, '#settings-answers-checked-2', code, 'answer.status.unchecked');
    await saysKey(walk, '#settings-answers-limit-2', code, 'settings.answers.status.limit.on');
    await onlyTheTable(walk, card, code);
    await page.locator(card).scrollIntoViewIfNeeded();
    await walk.picture(`a19-settings-two-models${code === 'pl' ? '-polish' : ''}`, { whole: true });
    await openPage(page, 'home');
    await ready();
  });

  await step(`${name}: what a simple check found stands under the model's words, one line each: a number that is in no passage, no matching sentence (the passages are then open), quoted words that are in no passage, an answer cut off, an answer that also says it found nothing, a question that asks two things, a marker of the model in a passage`, async () => {
    for (const mark of ['number', 'nosource', 'quote', 'cut', 'both', 'two', 'marker']) {
      await askForCard(walk, asked[mark][0]);
      const lines = (await page.locator('#answer-marks li').allTextContents()).map(trimmed);
      const wanted = pattern(walk, code, MARK[mark], mark === 'number' ? { value: asked.number[2] } : {});
      check(lines.some((line) => wanted.test(line)), `for "${asked[mark][0]}" the card does not say ${MARK[mark]}; it says ${JSON.stringify(lines)}`);
      await onlyTheTable(walk, '#answer', code, [(await walk.state()).answers.reader.name]);
      // The mark stands under the model's words and above the sentence that a model wrote this.
      const order = await page.evaluate(() => ['answer-text', 'answer-marks', 'answer-say-1'].map((id) => Math.round(document.getElementById(id).getBoundingClientRect().top)));
      check(order[0] < order[1] && order[1] < order[2], `the marks stand at ${JSON.stringify(order)}`);
      if (mark === 'nosource') {
        check((await walk.count('#answer-source')) === 0 && (await walk.count('#answer-say-3')) === 0, 'a source is shown for an answer that matches no sentence');
        check((await walk.count('#answer-passages pre')) >= 1, 'the passages are not open for an answer without a source');
      }
      if (code === 'en' || mark === 'number') await walk.picture(`a20-mark-${mark}${code === 'pl' ? '-polish' : ''}`, { whole: true });
    }
  });

  await step(`${name}: the model finds no answer: the card says so, and that this is no proof, without the sentence that a model wrote this; words no document holds, and a question of numbers only: no card, the line the box has for it`, async () => {
    await askForCard(walk, asked.declined);
    await saysKey(walk, '#answer-declined', code, 'answer.result.declined');
    check((await walk.count('#answer-say-1, #answer-text, #answer-source')) === 0, 'a declined answer shows a source, an answer or "a model wrote this"');
    await saysKey(walk, '#answer-say-2', code, 'answer.say.2');
    await onlyTheTable(walk, '#answer', code, [(await walk.state()).answers.reader.name]);
    await walk.picture(`a21-declined${code === 'pl' ? '-polish' : ''}`, { whole: true });
    const before = standIns(walk);
    await askForLine(asked.none, 'ask.result.none');
    await askForLine(asked.nowords, 'ask.result.nowords');
    check(JSON.stringify(standIns(walk)) === JSON.stringify(before), 'a question without a passage started or ended a process');
  });

  await step(`${name}: "See what an app would get" shows the one passage for the same question under the card, as a trial does, and asks the model nothing; "Ask something else" empties the box`, async () => {
    await askForCard(walk, asked.answer[0]);
    const mark = walk.sent.length;
    await paced(walk);
    await page.locator('#answer-app').click();
    await page.locator('#trial').waitFor({ state: 'visible', timeout: WAIT });
    const since = walk.sent.slice(mark).filter((one) => one.startsWith('POST'));
    check(JSON.stringify(since) === JSON.stringify(['POST /api/try']), `the button sent ${JSON.stringify(since)}`);
    check((await walk.count('#answer')) === 1, 'the answer card went when the passage of an app came');
    const boxes = await page.evaluate(() => ['answer', 'trial'].map((id) => document.getElementById(id).getBoundingClientRect()).map((box) => [Math.round(box.top), Math.round(box.bottom)]));
    check(boxes[1][0] >= boxes[0][1], `the two cards lie over each other: ${JSON.stringify(boxes)}`);
    if (code === 'en') await walk.picture('a22-answer-and-trial', { whole: true });
    await page.locator('#answer-again').click();
    await eventually(async () => (await walk.count('#answer, #trial')) === 0, WAIT, 'a card stays after "Ask something else"');
    check((await page.locator('#ask-input').inputValue()) === '', 'the box keeps the question');
  });

  await step(`${name}: the model is busy with a question of another window: the box says so and counts nothing`, async () => {
    await paced(walk);
    const other = await walk.post('/api/ask', { question: asked.long });
    const before = (await walk.state()).trial.since_start;
    expectHttp(409, '/api/ask');
    walk.questions.pop(); // the next press is refused and not counted
    await ask(walk, asked.answer[0]);
    await said('answer.status.busy');
    await onlyTheTable(walk, '#answer-said', code);
    check((await walk.state()).trial.since_start === before, 'a refused question was counted');
    await walk.post('/api/ask/stop', { id: other.id });
    await noStandIn(walk, 'after the other window stopped its question');
  });

  await step(`${name}: the model's program ends while it writes: "The model stopped before it finished. Ask again."; no answer within the deadline (${ASK_SECONDS} s here): that it was stopped after two minutes; not enough memory: its own line; after each the next question is answered by a new program`, async () => {
    await askForLine(asked.die, 'answer.result.stopped');
    await noStandIn(walk, 'after the program ended by itself');
    await askForLine(asked.slow, 'answer.result.slow', ASK_SECONDS * 1000 + WAIT);
    await noStandIn(walk, 'after the deadline');
    await askForLine(asked.memory, 'answer.error.memory');
    await noStandIn(walk, 'after the refusal for memory');
    await askForCard(walk, asked.answer[0]);
    check(standIns(walk).length === 1, 'no new process answers after the failures');
  });

  await step(`${name}: the model's program refuses the file's bytes: no card; the line above the box says that the file is not the measured one, with the command, until another file lies there`, async () => {
    await ask(walk, asked.wrongfile).catch(() => {});
    await saysKey(walk, '#answers-line', code, 'answers.status.wrongfile');
    check((await walk.count('#answer, #answer-said')) === 0, `something is said beside the state: ${await walk.text('#main')}`.slice(0, 300));
    check((await walk.text('#answers pre')) === 'wdva gate setup', 'the command is missing');
    check((await walk.state()).answers.state === 'wrong_file', 'the app does not say wrong_file');
    await noStandIn(walk, 'after the refusal of the file');
    // "Ask" then shows the passage an app would get.
    await ask(walk, asked.answer[0]);
    await page.locator('#trial').waitFor({ state: 'visible', timeout: WAIT });
    await putTrialAway(walk);
    fs.writeFileSync(walk.modelFile, 'another file in its place');
    await eventually(async () => (await walk.state()).answers.state === 'ready' && (await walk.count('#answers')) === 0, WAIT, 'with another file in the place answers are not ready again');
  });

  await step(`${name}: passages from two documents: the card says from how many and names them; a word the owner listed for replacement: the card says how many were replaced, and neither the passages nor the answer show it`, async () => {
    await walk.post(`/api/documents?collection=documents&name=${encodeURIComponent(asked.second[0])}`, asked.second[1]);
    await askForCard(walk, asked.several[0]);
    const lines = (await page.locator('#answer-marks li').allTextContents()).map(trimmed);
    const several = lines.find((line) => pattern(walk, code, MARK.several, { n: 2 }).test(line));
    check(several && several.includes(asked.title), `the card does not name the two documents: ${JSON.stringify(lines)}`);
    await walk.picture(`a23-mark-several${code === 'pl' ? '-polish' : ''}`, { whole: true });
    await walk.post('/api/replaced-strings', { text: asked.listed });
    await askForCard(walk, asked.replaced[0]);
    const now = (await page.locator('#answer-marks li').allTextContents()).map(trimmed);
    check(now.some((line) => pattern(walk, code, 'ask.status.replaced').test(line)), `the card does not say that words were replaced: ${JSON.stringify(now)}`);
    if ((await walk.count('#answer-passages')) === 0) await page.locator('#answer-passages-button').click();
    await page.locator('#answer-passages').waitFor({ state: 'visible', timeout: WAIT });
    const card = await walk.text('#answer');
    check(!card.includes(asked.listed), 'the card shows the listed words');
    await onlyTheTable(walk, '#answer', code, [(await walk.state()).answers.reader.name]);
    if (code === 'en') await walk.picture('a24-replaced', { whole: true });
  });

  await step(`${name}: leaving Home while the model writes stops the question: the app is told, and the model's program is gone`, async () => {
    await press(walk, asked.long);
    await saysKey(walk, '#ask-working', code, 'answer.status.writing');
    const mark = walk.sent.length;
    const over = onItsWay(walk, 404);
    await openPage(page, 'documents');
    await eventually(() => walk.sent.slice(mark).includes('POST /api/ask/stop'), WAIT, 'the page did not tell the app to stop');
    await noStandIn(walk, 'after Home was left');
    await over();
    await openPage(page, 'home');
    check((await walk.count('#answer, #ask-working, #answer-said')) === 0, 'Home kept something of the question');
  });

  await step(`${name}: "Lock now" while the model writes: the locked screen says that the vault locked before the answer was ready and nothing was kept; the model's program is gone; after the unlock Home shows nothing of it`, async () => {
    await press(walk, asked.long);
    await saysKey(walk, '#ask-working', code, 'answer.status.writing');
    const over = onItsWay(walk, 409);
    await page.locator('.side-foot button.lock-now').click();
    await page.locator('#unlock-passphrase').waitFor({ state: 'visible', timeout: WAIT });
    await saysKey(walk, '#locked-answer', code, 'locked.status.answer');
    await noStandIn(walk, 'after the lock');
    const locked = notOfTable(await textsIn(page, '.gate-card', 'time, .path'), walk.tables[code], [walk.product, path.basename(walk.store), /^[\d\s.,:]+$/]);
    check(locked.length === 0, `the locked screen shows what is no text of the table: ${JSON.stringify(locked)}`);
    check((await walk.state()).answers === null, 'a locked vault says something about answers');
    await walk.picture(`a25-locked-while-writing${code === 'pl' ? '-polish' : ''}`);
    await over();
    await unlock(walk);
    check((await walk.count('#answer, #ask-working, #answer-said')) === 0, 'after the unlock Home shows something of the question');
    check((await walk.count('#locked-answer')) === 0, 'the line of the locked screen stays');
    walk.questions.length = 0; // (the walk's own pacing; the app's minute goes on)
    walk.questions.push(...Array(A_MINUTE.questions - 4).fill(Date.now()));
  });

  await step(`${name}: more questions in a minute than the app answers: the box says to wait a moment, in the words it has for a trial, and no process is started for it`, async () => {
    // The minute is filled by a second window, with questions that find nothing and cost nothing.
    let refused = '';
    for (let asking = 0; asking < 25 && !refused; asking += 1) refused = await walk.post('/api/try', { question: asked.none }).then(() => '', (error) => error.message);
    check(/answered 429/.test(refused), `the app answered 25 questions in a minute: ${refused}`);
    expectHttp(429, '/api/ask');
    await page.fill('#ask-input', asked.answer[0]);
    await page.locator('#ask-button').click();
    await saysKey(walk, '#ask-error', code, 'ask.error.slow');
    check((await walk.count('#answer')) === 0, 'a card came for a refused question');
    await onlyTheTable(walk, '#ask-error', code);
    await walk.picture(`a26-too-many${code === 'pl' ? '-polish' : ''}`);
  });

  await closing(walk);
}

// =====================================================================================
// Run C: a demo
// =====================================================================================

async function demoRun(browser) {
  // The facts file says "ready" and a table is there: a demo has no model all the same.
  const walk = await begin(browser, 'C', { args: ['--demo'], answers: { facts: { state: 'ready' }, table: tableFor('en') }, vault: false });
  const page = walk.page;

  await step('C: a demo says above the box that it has no model and shows no command; "Ask" shows the passage an app would get; the app refuses a question to the model and starts no process', async () => {
    await started(walk.app);
    walk.base = walk.app.url;
    await page.goto(walk.base);
    await page.locator(FRAME.simple).waitFor({ state: 'visible', timeout: WAIT });
    await readTables(walk);
    await saysKey(walk, '#answers-line', 'en', 'answers.status.demo');
    check((await walk.count('#answers pre')) === 0, 'a demo shows a command for answers');
    await onlyTheTable(walk, '#answers', 'en');
    check((await walk.state()).answers.state === 'demo', `the demo's state says ${(await walk.state()).answers.state}`);
    await ask(walk, 'When is the rent due?');
    await page.locator('#trial').waitFor({ state: 'visible', timeout: WAIT });
    check(walk.sent.includes('POST /api/try') && !walk.sent.includes('POST /api/ask'), 'the demo sent the question to the model');
    const refusal = await walk.post('/api/ask', { question: 'When is the rent due?' }).then(() => 'answered', (error) => error.message);
    check(/answered 409/.test(refusal) && /"reason":\s*"demo"/.test(refusal), `a question to the model was answered with: ${refusal}`);
    check(standIns(walk).length === 0, 'a demo started the model\'s program');
    await walk.picture('a30-demo', { whole: true });
    await openPage(page, 'settings');
    await saysKey(walk, '#settings-answers-line', 'en', 'answers.status.demo');
    await openPage(page, 'home');
  });

  await closing(walk);
}

// =====================================================================================
// Run D: this computer as it is
// =====================================================================================

async function realRun(browser) {
  const walk = await begin(browser, 'D');
  const page = walk.page;
  const expected = process.env.GATE_EXPECT_ANSWERS || '';

  await step(`D: this computer as it is, nothing put in the place of anything: ${expected ? `the state is "${expected}"` : 'whatever keeps the model from answering here'} is said above the box, "Ask" shows the passage an app would get, and the app refuses a question to the model with the state's word`, async () => {
    await open(walk);
    await create(walk);
    await page.locator('#first-sample').click();
    await page.locator('#first-sample-said').waitFor({ state: 'visible', timeout: WAIT });
    const state = (await walk.state()).answers.state;
    console.log(`note  on this computer the app says of answers: "${state}"`);
    if (expected) check(state === expected, `the app says "${state}", not "${expected}"`);
    if (state === 'ready') {
      note('answers are ready on this computer with a real model: run D has nothing to look at, and asks no model');
      return;
    }
    check(Object.prototype.hasOwnProperty.call(NOT_READY, state), `the app says a state the walk does not know: "${state}"`);
    const [key, command] = NOT_READY[state];
    await saysKey(walk, '#answers-line', 'en', key);
    check((await walk.count('#answers pre')) === (command ? 1 : 0), `the command is ${command ? 'missing' : 'shown'}`);
    await onlyTheTable(walk, '#answers', 'en');
    await ask(walk, null);
    await page.locator('#trial').waitFor({ state: 'visible', timeout: WAIT });
    check(walk.sent.includes('POST /api/try') && !walk.sent.includes('POST /api/ask'), 'the question went to the model');
    const refusal = await walk.post('/api/ask', { question: 'When does the rental agreement end?' }).then(() => 'answered', (error) => error.message);
    check(/answered 409/.test(refusal) && /"code":\s*"answers_not_ready"/.test(refusal) && refusal.includes(`"${state}"`), `a question to the model was answered with: ${refusal}`);
    await walk.picture('a40-home-as-it-is', { whole: true });
  });

  await closing(walk);
}

// =====================================================================================
// The runs
// =====================================================================================

run(async () => {
  deadline(25);
  const folder = path.join(shortDirectory('ga-'), 'files');
  fs.mkdirSync(folder);
  const files = { flat: path.join(folder, 'flat-notes.txt') };
  fs.writeFileSync(files.flat, `${FLAT.join('\n\n')}\n`);
  const browser = await openBrowser(options, 'a');
  const runs = {
    A: () => countRun(browser, 'A', 'en', files),
    P: () => countRun(browser, 'P', 'pl', files),
    BEN: () => statesRun(browser, 'BEN', 'en'),
    BPL: () => statesRun(browser, 'BPL', 'pl'),
    C: () => demoRun(browser),
    D: () => realRun(browser),
  };
  for (const name of RUNS) if (runs[name]) await runs[name]();
  for (const figure of counted) console.log(`presses, run ${figure.run}, ${figure.what}: ${figure.presses} (and ${figure.typed} fields typed into, ${figure.dialogs} file dialog(s))`);
  await finish(browser);
});
