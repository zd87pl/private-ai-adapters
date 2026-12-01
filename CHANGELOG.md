# Changelog

All notable changes to wdva are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the package follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While the version is below 1.0 the project is alpha: a minor release may change
the Python API or the command line. The vault file format has a version of its
own, the version byte described in [docs/FORMAT.md](docs/FORMAT.md), which
changes only when the bytes on disk do.

## [Unreleased]

### Added

- **Locktender (preview)**: a local app that stands between a vault of your
  documents and the AI apps on the same computer. [docs/GATE.md](docs/GATE.md)
  is its guide, [docs/GATE_FORMAT.md](docs/GATE_FORMAT.md) specifies its files
  and what travels on its local connections, and a section of
  [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md#locktender) says where its
  protection stops. A copy of each document is sealed in a store directory
  under a passphrase; the file that was added stays where it was, not
  encrypted. An app can search the documents and read single passages of at
  most 800 characters, inside limits per app, per kind of app (hosted or local)
  and per document; where the owner asks for it, each passage waits for an
  approval that shows the exact text. Every result is appended to a sealed,
  hash-chained record with its exact text before it is handed over. The app
  runs on macOS and Linux, not on Windows. It bounds and shows what leaves and
  cannot recall it; the guide lists what it does not do.
- **`wdva gate app`**: starts the app and serves its interface on the loopback
  address, in the browser. Each browser tab has to present, once, the pairing
  code that the terminal prints; the page then holds a session for that tab,
  which it sends in a header, and the app sets no cookie. `--demo` runs on
  invented documents in a temporary store with a played agent and without
  pairing, `--lock-after` sets when the vault locks itself (eight hours by
  default), `--view basic` or `--view pro` opens the page on Home or on
  Overview of the six pages under Settings and keeps the choice beside the
  vault, and `--window` is an experimental window of its own, which pairs
  like the browser. At start the terminal says where the vault and the page
  are and, when no AI app could connect to this installation, why. A demo
  that stops prints one more line, the command that starts the app on a vault
  of your own.
- **The page: Home, Documents, Activity and Settings.** Home shows what waits
  for your yes, a box that asks your documents, four tiles that connect an
  app, and the three answers apps were given last, each with its exact text
  one press away. Home changes few things: it adds a document, connects an app
  with one kind of access, "Ask me each time", and disconnects it. Documents
  adds and removes documents and says, under what you added, which apps can
  ask for it. Activity lists every answer an app was given and, under
  "Stopped", the calls that were stopped. A row says how much: a passage is
  counted by its own length, which is the figure its card showed, a search
  by its whole answer, and a search that quoted nothing says "nothing quoted". Settings keeps the language, the page to open
  on and the command that starts the app again, and leads to six pages with
  every setting, Overview, Activity, Approvals, Documents, Apps and Vault,
  which are in English: "Can read", limits, pauses, a second group of
  documents and apps whose model runs on this computer are set there. A page
  "How it works and what it cannot do" says the rest in sentences. A new
  vault and the demo open on Home; a vault that was made before the page
  kept its choice opens on Overview until you choose Home under "Open on".
  What an app is given does not depend on the page you look at.
- **"Ask your documents", a trial on your own computer.** A box on Home takes
  a question and shows the one passage an app's search would find for those
  words, as an approval card would show it, with the words it was found by
  and who could get it under the vault's settings. Nothing is sent, nothing
  is counted against a limit and nothing is recorded. The box finds whole
  words exactly as they stand and, without the model of the next entry,
  writes no answer. It needs the passphrase
  typed within the last ten minutes and keeps its own time for that: typing
  the passphrase for the box does not allow a change that lets more leave.
  It answers 20 questions a minute. Home says how many were asked since the
  vault was unlocked, and since the app was started where that is more;
  locking does not clear the second count.
- **Answers on Home from a small model on your own computer.** Once answers
  are set up (the next two entries), "Ask" in the box gives the passages it
  finds, three at most, to a language model that runs on the same computer,
  and Home shows a card: the sentence of your document that shares most with
  the answer, with its document and passage, then the model's answer, then
  "A small model on this computer wrote this from the passages below, and it
  can be wrong." and "Nothing was sent and nothing was recorded." The source
  sentence is picked by the app, not quoted by the model, and proves nothing.
  A line under the answer says what simple checks found: a number or quoted
  words that are in no passage, no matching sentence, an answer that was cut,
  a question that asks two things, passages from several documents. Buttons
  show the passages the model read and the passage an app would get. The
  model runs in a process of its own that is given no key; words listed for
  replacement are replaced before it sees a passage or the question. Neither
  the question, the passages nor the answer is sent, recorded or counted,
  so the box keeps the trial's rule: the passphrase typed within the last ten
  minutes, with the minutes left shown under the box, and 20 questions a
  minute. One question is answered at a time and is given up after two
  minutes. Until answers are set up, and in the demo, a line above the box
  says what is missing and the box shows the passage an app would get, as
  before. The page Settings has a card "Answers". No adapter is loaded in
  this version: the model knows nothing of your documents but the passages
  of one question. The model can be wrong. On the project's 90 test
  questions about six invented documents, through the app's own path on a
  Linux machine: Phi-4-mini-instruct 46 of 72 right, 16 wrong, 10 declined,
  and 2 of 18 questions without an answer answered with an invention;
  gemma-4-E4B-it 48, 4 and 20, and none invented; Polish 13 and 15 of 24.
  The answers were read and marked by AI models working for the project, with
  a blind second reading of a sample of 68 that agreed on all 68; no person
  marked them and no lawyer or doctor took part. **None of this has been
  run on a Mac by the project**: not the engine's file for a Mac, not the
  graphics processor, not the memory, not the speed. It is not yet run on a
  32 GB Mac. The walk-through of the page in a browser used a stand-in in
  the model's place.
- **`wdva gate setup`**: sets up answers, in two steps that each say what
  they will fetch and from where, and ask first. The first installs the
  engine that runs the model, `llama-cpp-python` 0.3.38, about 29 MB from its
  maker's release page on github.com, by running uv or pip with the file's
  SHA-256, into the environment the app is installed in and without the other
  packages that file names. The second downloads one model file from
  huggingface.co, chosen by the computer's memory from a list of measured
  models that ships with the package: Phi-4-mini-instruct as a third party's
  4-bit file (2.5 GB) for a computer with 16 GB, gemma-4-E4B-it as its
  maker's 4-bit file (5.2 GB) for 32 GB or more, none below 16 GB. A broken
  download continues; the file is accepted only with the listed size and
  SHA-256; then the model is asked one test question. `--from FILE` takes a
  file you fetched yourself, `--verify` only hashes the file that is there,
  `--no-model` stops after the engine, `--yes` answers both questions, and
  `--reader ID` names another model of the list. The model file lies in a
  folder of its own beside the default vault, `locktender-models`, outside
  every vault's folder and not sealed: it is a public file. The app's own
  metadata names no engine, so the install line of the app is unchanged, and
  an update of the app with `uv tool upgrade` removes the engine until the
  command is run again. **This ends a promise**: until now Locktender
  "contained no code that connects to the internet". The package now holds
  one module that downloads (`wdva/fetch.py`), used by this one command,
  after a question, for the one file the command names; the command also
  starts an installer that fetches the engine, after a question of its own.
  The app itself, `wdva gate app`, still opens no connection, starts neither
  of them and shows no install line or address: the page names the command
  and nothing more. A test holds that no other module of the package imports
  a network client.
- **`wdva gate check`**: asks the model 30 fixed questions about invented
  documents that ship with the package (`--full`: all 90) and compares the
  answers with the project's own run of the same file. It opens no vault and
  sends nothing. It prints the engine and whether the graphics processor is
  used, the model file, the seconds an answer took, the memory the model's
  process took against what a computer of that size is allowed (6 GB of 16,
  12 GB of 32), and how many answers fall in the same class as measured, and
  ends with `PASSED` or one `FAILED` line (exit codes 0, 1 and, where
  something is missing, 2). It writes the same facts, without any text of a
  question or an answer, to `check.json` beside the model file; the page then
  says that this computer was checked. On the project's Linux machine it
  passed for the smaller model, on the processor only. It exists because the
  project has no Mac: on a Mac it is the first run there is.
- **A model for each language of a question.** Each model of the list names
  the languages it is offered for. A question's language is decided by a
  small rule of words of the app's own (Polish letters, Polish and English
  function words; else the language of most of its passages; else English),
  and the question goes to the model for that language that fits the
  computer and whose file is there, else to the model for English. The model
  is told the language to answer in, and a decline is said in the page's own
  words. One model runs at a time: a question in the other language ends the
  loaded model's process and waits until it is gone before the other starts,
  and the box says "Loading the model…" meanwhile. `wdva gate setup` offers a
  model of its own for Polish as a second `[y/N]` question where one fits
  (`--yes` answers it with no, `--with-polish` fetches it without asking, or
  says why nothing was fetched and ends with 2; a model a saved check found
  too large for the computer is neither offered nor fetched),
  and `wdva gate setup --verify` hashes every model's file that the check
  would check;
  `wdva gate check` checks every model whose file is in the models folder, each
  on the questions of its languages. Settings lists each model with the
  language of its questions, and the card's foot names the model that
  answered. The list holds a third model, Bielik-Minitron-7B-v3.0-Instruct
  (SpeakLeash, Apache-2.0), offered for Polish only because it is made for
  Polish, not because it measured better (16 of 24 Polish questions right in
  its stored run, against 13 and 15). A second set of 55 Polish questions,
  with two more invented Polish documents, ships beside the test. On it the
  three models, marked by an AI model, were right on 31, 32 and 33 of the 45
  with an answer (Phi, Gemma, Bielik), again within chance; Bielik declined
  13 of them in English. Run again with the app's instruction that names the
  language, Bielik was right on 32 of the 45 and Gemma on 32, but Bielik still
  declined 10 in English and invented an answer to 4 of the 10 without one
  (Gemma: none in English, 1 invented); on the 90 it kept its counts (49
  right, 7 wrong, 16 declined of 72; 18 declined of 18) yet declined all 9 of
  its declined Polish questions in English. It did not meet the conditions to
  answer and does not answer in this version. AI models marked every answer,
  blind to the model. The runs and their marks are kept in
  `tests/data/answers/` with their hashes pinned.
- **"Connect" writes Locktender's entry into an AI app's settings file.**
  Three tiles on Home stand for a program whose settings file the app can
  write: "Claude" for Claude Desktop, "ChatGPT" for the ChatGPT desktop app
  and Codex, which by OpenAI's documentation read one file, and "Grok" for
  Grok Build. A press on a tile has the app read that one file and say in
  fixed words what it found. "Connect" then adds the app to the vault, with
  "Ask me each time" where the vault has one group of documents and with
  nothing where it has several, and writes one entry, named `locktender`,
  into the file: the command that starts the program which carries the
  app's requests to Locktender. The text is edited where the entry goes and
  nowhere else, a copy of the file as it was is kept beside it before each
  change (its name ends in `.before-locktender` or `.last-locktender`), the
  change is in the record before it is made, and the file is read back.
  "Disconnect" removes the app from the vault and takes that entry out again;
  an entry that points elsewhere is left. "Connect" needs the passphrase
  typed within the last ten minutes, and so does a "Disconnect" that changes
  the file. The fourth tile, "Other app", writes nothing and shows text to
  paste, and so does "Show the text to paste" wherever the app does not
  write. **This ends a promise**: until now Locktender wrote no file
  outside the vault's folder and changed no setting of another program. It
  now writes that one kind of file, on your press. It writes no file that it
  could not read, that is a link or lies in a folder that is a link, that is
  larger than 1 MiB, has a second name or belongs to another account, that
  was changed in the last five seconds or while it was read; it creates no
  folder, and it writes no entry that names a Python or a vault in a folder
  for temporary files or in a place others can change. The write was tested
  against settings files made for the tests. It was not tried with Claude
  Desktop, the ChatGPT desktop app, Codex or Grok Build, and not by hand on a
  Mac.
- **English and Polish.** The page before the vault is open, Home, Documents,
  Activity, Settings, the approval card, the sheets and the page "How it
  works" are in either language, chosen with a switch on every screen and
  kept beside the vault. Numbers, times and plural forms follow the language.
  The six pages under Settings, the sentences the app itself answers with and
  what an AI app is told stay in English. The Polish texts have not been read
  by somebody who writes Polish for a living; where the two differ, the
  English text is the one that was specified.
- **A new vault begins with three cards on Home**, "Start here": "Add a
  document" (or an invented sample document, a rental agreement, in the
  language of the page), "Ask your documents", and "Connect an app". Each
  card is the part of Home it names, so nothing has to be learnt twice. The
  cards go when the vault has a document and an app and you have seen a
  passage in the box or an app has called, or when you hide them. From the
  pairing screen it takes three presses to the first passage in the box,
  five to "Connected" and six to the first passage a caller reads through
  the written entry; a walk-through counts them.
- **The demo has a card on Home.** It says in one sentence where the demo is:
  an app is about to ask, a passage waits, it was released or not, it was
  read. The played app asks again for the passage that waited when the
  card's button "Have the played app ask again" is pressed, and at no other
  time, whatever your answer was. A demo connects nothing: its tiles look at
  no file, and the three routes of a settings file refuse.
- **A small file beside the vault**, `run/interface.json` in the store
  directory. It holds two or three words: on which page the app opens,
  whether the first steps are done, and your language once you chose one. It
  holds nothing from the vault, it is not sealed, it is no setting of the
  vault, and writing it leaves no entry in the record. A file that is missing
  or holds anything else counts as no file: the vault then opens on Overview,
  and it unlocks all the same.
  [docs/GATE_FORMAT.md](docs/GATE_FORMAT.md#the-interface-file) specifies it.
- **New answers and words of the app's own API**, for whoever calls it
  without the page. `POST /api/try` is the trial question; it answers 403
  `trial_reauth_required` when the passphrase was last typed more than ten
  minutes ago and 429 `too_many` above 20 questions a minute, and
  `POST /api/reauth` takes `"scope": "trial"`. `POST /api/connect/<host>/look`,
  `POST /api/connect/<host>` and `POST /api/connect/<host>/remove` deal with
  the settings file of `claude-desktop`, `chatgpt-desktop` or `grok-build`.
  The look answers one of fourteen words for what it found (`busy` is the
  one for a file that was written or replaced while it was read). A connect
  that writes nothing says why in a word of its own (`recent`, `by_hand`,
  `no_copy`, `failed`, `expands`, `unstable`, `moved`, `other_kind`,
  `not_ready`) or answers 409 `changed` for a file that is not what the owner
  was shown; in a demo the three routes answer 409 `demo`. An upload that is refused carries a word for why in `reason`.
  An entry of the kind `release` in `GET /api/activity` says in two more
  fields how much of it was text of a document: `document_text`, and for a
  passage `passage_characters`, its length without the lines added around it.
  A `policy` entry of the record whose `by` begins with `connect` or
  `disconnect` says that a settings file was about to be changed, or was
  left; its policy can be the one that was in force before, which a version
  from before this entry shows as a save without a change. And the sentence
  an AI app is given for a passage that waits no longer names a page: "Ask
  the user to open the Locktender page in their browser and answer the
  request …".
- **`wdva gate mcp`**: the program an agent application starts, a Model
  Context Protocol server on standard input and output with three read-only
  tools, `locktender_status`, `locktender_search` and `locktender_read`. It
  holds no key and passes every call to the running app. It needs Python 3.11
  or newer and the MCP SDK.
- **`wdva gate config HOST`**: prints the configuration that connects one
  application that starts local MCP servers. `HOST` is `claude-desktop`,
  `claude-code`, `chatgpt-desktop`, `codex`, `grok-build`, `openclaw` or
  `generic`. `grok-build` is xAI's coding agent for the terminal: it prints
  the section for `~/.grok/config.toml` and the `grok mcp add` line. The
  ChatGPT desktop app has a `HOST` of its own, apart from Codex:
  `chatgpt-desktop` prints the section for `~/.codex/config.toml`, the file
  that app shares with Codex according to OpenAI's documentation, and `codex`
  prints the `codex mcp add` line with the same section as the other way. For
  `chatgpt-web`, `claude-web`, `grok-web` and `grok-bot` the command says why
  assistants on the web and on phones cannot be connected. The forms follow
  each application's documentation and have not been tried with the
  applications themselves.
- **Extras**: `mcp` (the MCP SDK, installed on Python 3.11 and newer) and
  `gate` (`mcp` and `pdf` together, everything the app can use). `all` now
  includes `mcp`.
- **Tests and continuous integration for the app**: its tests run on Linux and
  macOS with Python 3.11 and 3.13. Three walk-throughs in `tests/browser/`
  drive the interface in a real browser against the real app:
  `journey_demo.js` walks the demo with its card, `journey_real.js` a new
  vault on the six pages under Settings from pairing to Ctrl-C, and
  `journey_home.js` Home, the box that asks, the four tiles with "Connect"
  and "Disconnect" against settings files in a home made for the run, and
  the plain pages, in English and Polish. The CI job "Browser" runs them in
  Chromium on Linux and in WebKit on macOS. No AI app takes part in them. Not
  tested: a person at a Mac, Safari itself, a real conversation in any AI
  app, what an AI app does with the entry "Connect" writes, and `--window`.
- **Gone since earlier states of this preview**, none of which was released.
  The page had two views, "Basic" and "Pro", with a control "View" between
  them: Home and the pages beside it stand where Basic stood, and Pro is the
  six pages under Settings. A new vault was led through a first run in four
  steps, "Passphrase", "App", "Documents" and "First question": the
  passphrase screen and the three cards "Start here" took their place. The
  last of those steps had a button "Check the file", which read an app's
  settings file and answered one word, through the route
  `POST /api/apps/<name>/connect/check`: the route and the button are gone,
  and a tile's sheet looks at the file instead. The card "Finish setting up",
  the demo's guide under "Approvals" and the walk-through `journey_basic.js`
  went with them. Addresses of the page moved: `#/documents` and `#/activity`
  are the plain pages now, the six pages are at `#/pro/…`, and the old
  addresses of the six pages, of Basic and of the first run lead to where
  their pages are.

### Changed

- **The package `wdva` now holds network code**, in one module, for one
  command of Locktender. **This ends a promise**: until now the guide said
  "wdva has no network code" and "wdva itself opens no network connections".
  `wdva gate setup` downloads the model file you agree to, after asking, and
  sends nothing about you or your documents; the site learns your network
  address and which file you fetch. No other command opens a connection:
  `keygen`, `seal`, `unseal`, `inspect`, `rekey`, `destroy-key`, `train`,
  `query` and `chat` are as they were, and transformers still contacts the
  Hub when it resolves a base model by its name unless you work offline.
  There is still no telemetry.
- **The extra `gate` also requires typing-extensions**, which the process
  that runs the model for Locktender's answers needs. It installs no
  language model and no engine for one.
- **The `pdf` extra needs pypdf 7.0.1 or newer**; the floor was 4.0. The
  extras `gate` and `all` include `pdf`, so the same holds for them. Older
  releases of pypdf are named in security advisories about crafted PDF files
  that take very long to read or use up memory. pypdf is what reads PDF files
  for `wdva train` and for Locktender.
- **Continuous integration tests every commit once.** A branch of this
  repository is tested when it is pushed, and a pull request is tested as a
  pull request only when it comes from a fork. Before, a push to a branch with
  an open pull request started every job twice.

## [0.1.0] - 2026-11-12

The first working release. Everything before it was a prototype that could
neither train an adapter nor apply one, and it was never published.

### Added

- **Vault format, version 1**, specified in [docs/FORMAT.md](docs/FORMAT.md):
  one authenticated file with a magic number, a version byte and a small
  public header, encrypted with XChaCha20-Poly1305 under a per-file subkey
  derived with HKDF-SHA256. A vault is locked either with a 256-bit key or
  with a passphrase stretched by scrypt. `seal`, `unseal`, `seal_to_file`,
  `unseal_file`, `read_header` and `is_vault` work on arbitrary bytes and need
  only the core install.
- **`SecretKey`**: a 256-bit key that is redacted in `repr()`, refuses to be
  pickled, compares in constant time, is saved with owner-only permissions and
  can be wiped in place (best effort). `destroy_key_file` overwrites and
  deletes a key file, and refuses anything that is not one.
- **`AdapterBundle`**: a PEFT adapter held in memory (adapter config,
  safetensors weights and private notes), encrypted as one payload, with
  lossless import from and export to a standard PEFT adapter directory. It
  describes its tensors without importing torch.
- **Training that really trains**: `train_adapter` and `TrainingConfig`
  fine-tune a LoRA or DoRA adapter on documents (text, Markdown, and PDF with
  the `pdf` extra), raw strings and prompt/response examples, and seal the
  result straight into a vault. The loop writes no checkpoints and no plaintext
  adapter files. It reports the loss before and after, measured on every
  training sequence or on a fixed random sample of them, and says how many.
  Malformed examples and an unwritable output location are reported before
  the base model is loaded.
- **The `WDVA` engine**: one base model with encrypted adapters decrypted and
  injected in memory. Adapters can be hot-swapped, are zeroed in memory when
  unloaded (best effort), and can be bypassed per call with
  `use_adapter=False` for before-and-after comparisons.
- **Adapters cannot change the base model.** Only plain LoRA and DoRA adapters
  are accepted. The adapter's configuration goes through an allowlist, every
  tensor must be a LoRA or DoRA tensor present with the right shape, and both
  checks run before the model is touched; anything else raises
  `AdapterMismatchError`. Adapters saved with `modules_to_save` or with bias
  terms, which would overwrite base weights, are refused. Injection is all or
  nothing, a failed load leaves no adapter applied, and after every removal
  the engine checks that the base model's structure is what it was when
  loaded, and reloads the model if it is not.
- **Generation**: `generate`, and `stream` for output that arrives piece by
  piece, with chat templates applied the same way at training and at inference
  time. Both accept `adapter=` and `key=` to apply, use and remove an adapter
  for one request under a single lock, which is the pattern to use when
  several threads share an engine.
- **Command line**: `wdva keygen`, `seal`, `unseal`, `inspect`, `rekey`,
  `destroy-key`, `train`, `query` and `chat`. The first six need only the core
  install.
- **LangChain chat model**: `ChatWDVA` in `wdva.langchain` (the `langchain`
  extra), a text-only chat model on top of the engine with streaming and stop
  sequences. It never holds a key, and it refuses LangChain's response cache.
- **Packaging**: a `pyproject.toml` build with a `src/` layout, the `wdva`
  console script, and the extras `ml`, `pdf`, `langchain`, `all`, `test` and
  `dev`. The core install depends only on `pycryptodome`; the ML stack is
  imported lazily.
- **Typing**: the package ships `py.typed` and passes `mypy --strict`.
- **Test suite** that runs offline: known-answer vectors for the format, an
  independent reader written from the specification, and end-to-end training
  and inference tests against tiny models built on the fly. The documentation
  is under test too: links, every command line shown, the Python snippets of
  the README and the guide, which are run as printed, and the output it
  quotes, which must match the recorded runs kept in `docs/recordings/`.
- **Examples** in `examples/`: a quickstart, two people's adapters hot-swapped
  on one base model, sealing an adapter made with plain PEFT, and a LangChain
  chat.
- **Continuous integration**: lint and type checks; the core tests on Linux,
  macOS and Windows; the full suite with the ML stack on Linux, on macOS on
  Apple Silicon, and against the oldest supported version of every
  dependency; a build of the wheel that is installed and smoke-tested; and a
  release workflow that publishes to PyPI through Trusted Publishing.
- **Errors and warnings with one root each**: failures specific to the package
  (a wrong key, a damaged vault, an adapter that does not fit, a training run
  that diverged) derive from `WDVAError`, and its warnings from `WDVAWarning`.
  Bad arguments and file problems are the usual built-in exceptions.

### Changed

- The version was reset from the placeholder `1.0.0`, which was never
  published, to `0.1.0`, and the package is now labelled alpha.
- The default base model is `HuggingFaceTB/SmolLM2-360M-Instruct`.
- Python 3.10 or newer is required.
- The LangChain integration moved from `wdva.langchain_integration` to
  `wdva.langchain`, and its chat model is now called `ChatWDVA`.

### Removed

- The prototype's placeholder `train()`, which trained nothing, and its
  adapter loading, which decrypted an adapter and then did not apply it.
- The JSON-based file format. No working release ever produced one, so there is
  nothing to migrate; such a file is rejected with an explanatory error.
- The MLX backend. Like the rest of the prototype's inference code, it never
  applied an adapter. On Apple Silicon the engine selects PyTorch's MPS device
  instead. CI runs the full suite on Apple Silicon, but its runners expose no
  Metal device, so the test that trains and generates on MPS runs only on a
  real Mac.
- zstd compression. Trained weights barely compress, and leaving it out removes
  a class of decompression problems.
- The side effect of setting `HF_HUB_ENABLE_HF_TRANSFER` in the environment on
  import.
- `WDVALLM`, `WDVADocumentLoader`, `WDVAEmbeddings`, `WDVACallbackHandler` and
  the chain factory helpers `create_wdva_chain` and
  `create_conversational_chain`.
- `setup.py` and `requirements.txt`, replaced by `pyproject.toml`.
- Marketing claims about compliance and performance that could not be verified.

### Security

- **Key commitment.** Each vault stores a value derived from its key. That
  closes the gap by which an AEAD ciphertext can be crafted to open under more
  than one key, and it lets a wrong key be reported as `WrongKeyError` rather
  than as corruption.
- **The header is authenticated exactly as stored.** Every byte from the magic
  number to the end of the header is associated data for the AEAD. Unknown
  header fields are rejected.
- **Strict header parsing.** Duplicate keys, `NaN` and `Infinity`, numbers a
  double cannot hold, nesting deeper than 64 levels, and values of the wrong
  type are rejected, by writers and readers alike, so that two readers cannot disagree about what an
  authentic file says and a small hostile file cannot crash a parser.
- **Bounded scrypt parameters.** The cost recorded in a passphrase-locked vault
  is checked against fixed bounds before scrypt runs, so a hostile file cannot
  make a reader allocate arbitrary amounts of memory.
- **Keys are never accepted as command-line arguments.** The command line
  takes a key file, an interactive passphrase prompt or environment variables,
  and argument abbreviation is disabled so that `--key` is not accepted as a
  short form of `--key-file`.
- **Owner-only files, written atomically.** Key files, vaults and plaintext
  exports are written to a new file with mode 0600 on POSIX systems and then
  moved into place, so a failure never leaves a damaged file and an existing
  file with loose permissions is never written through. Refusing to overwrite
  is decided atomically. Reading a key file that others can access raises a
  warning.
- **Weights are validated as strictly as the safetensors library does** before
  they are sealed or reported, and values read from a vault are printed
  without control characters.
- **An engine cannot be pickled or copied**, since that would write a loaded
  adapter out in plaintext.
- **Pickle adapters are refused.** Only safetensors weights are accepted;
  `adapter_model.bin` is rejected because loading it can execute code.
- **Code in a model repository is never run.** Base models are loaded with
  `trust_remote_code` switched off. Left at its default, transformers asks on
  standard input whether to run such code, and a vault names the base model
  that `wdva query` loads.

[Unreleased]: https://github.com/zd87pl/private-ai-adapters/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/zd87pl/private-ai-adapters/releases/tag/v0.1.0
