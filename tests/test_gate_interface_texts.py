"""The two text tables of the owner's interface, read as text.

Every text the simple interface shows lives in one table per language
(``text-en.js``, ``text-pl.js``). These tests hold the tables to their rules
without a browser: the same keys in both, the plural forms of each language, the
same places for values, a budget of two sentences of explanation per screen, the
sentences that must stand word for word, the Polish glossary, and no claim about
another program that nobody checked.

The tables grew stage by stage. A key of the specification that no stage had
built yet was named in ``NOT_BUILT_YET``; the tests fail when such a key appears
while it is still listed there. Every part of the page is built now and the list
is empty: it stays, with its check, so that a key can only be named here while
the tables really lack it.
"""

from __future__ import annotations

import json
import re

from .test_gate_interface_files import FORBIDDEN_CLAIMS, STATIC, scripts, without_comments

TABLES = {"en": "text-en.js", "pl": "text-pl.js"}

# A key: lower-case words joined by dots; the last word may be a code of the app in capitals.
KEY = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*(?:\.[A-Z_]+)?")

# The plural categories of each language, as ``Intl.PluralRules`` names them.
FORMS = {"en": ("one", "other"), "pl": ("one", "few", "many", "other")}

# A place for a value: "{" and lower-case letters and "}". "${" is no place.
PLACE = re.compile(r"(?<!\$)\{([a-z]+)\}")

Value = str | dict[str, str]


def read_table(language: str) -> tuple[dict[str, Value], list[str]]:
    """One table as its keys and values, and every key in the order it is written (twice if twice).

    The form is fixed so that it can be read line by line: ``"key": "text",`` for one
    text, and for plural forms ``"key": {`` with a line ``form: "text",`` for each and
    a closing ``},``. Comments and empty lines are allowed between entries.
    """
    source = (STATIC / TABLES[language]).read_text(encoding="utf-8")
    head = "export const TEXT = Object.freeze({\n"
    assert source.count(head) == 1, f"{TABLES[language]} does not hold one table"
    body = source[source.index(head) + len(head) :]
    assert body.endswith("});\n"), f"{TABLES[language]} does not end with its table"
    table: dict[str, Value] = {}
    written: list[str] = []
    forms: dict[str, str] | None = None
    for line in body[: -len("});\n")].splitlines():
        if not line.strip() or line.startswith("  // "):
            continue
        if forms is not None:
            if line == "  },":
                forms = None
                continue
            form = re.fullmatch(r'    ([a-z]+): ("(?:[^"\\]|\\.)*"),', line)
            assert form is not None, f"{TABLES[language]}: not a plural form: {line!r}"
            assert form.group(1) not in forms, f"{TABLES[language]}: a form twice: {line!r}"
            forms[form.group(1)] = json.loads(form.group(2))
            continue
        entry = re.fullmatch(r'  "([^"]+)": (?:("(?:[^"\\]|\\.)*"),|(\{))', line)
        assert entry is not None, f"{TABLES[language]}: not an entry: {line!r}"
        key = entry.group(1)
        written.append(key)
        if entry.group(3):
            forms = {}
            table[key] = forms
        else:
            table[key] = json.loads(entry.group(2))
    assert forms is None, f"{TABLES[language]}: plural forms that do not close"
    return table, written


def tables() -> dict[str, dict[str, Value]]:
    return {language: read_table(language)[0] for language in TABLES}


def texts(value: Value) -> list[str]:
    """Every text of a value: the one text, or each of its plural forms."""
    return [value] if isinstance(value, str) else list(value.values())


def kind(key: str) -> str | None:
    """What kind of text a key names, by the first of its words that says so."""
    for word in key.split(".")[1:]:
        if word in ("say", "status", "result", "error", "title", "label", "button"):
            return word
        if word in ("placeholder", "chip"):
            return word
    return None


def words(text: str) -> int:
    return len(text.split())


def sentences(text: str) -> int:
    """How many sentences a text holds: its parts between a full stop, "?" or "!" and a space."""
    return len([part for part in re.split(r"(?<=[.?!])\s+", text.strip()) if part])


# -- the tables themselves ----------------------------------------------------------


def test_both_tables_have_the_same_keys() -> None:
    read = {language: read_table(language) for language in TABLES}
    for language, (table, written) in read.items():
        assert len(written) == len(set(written)), (
            f"{TABLES[language]} has a key twice: "
            f"{sorted(key for key in set(written) if written.count(key) > 1)}"
        )
        for key in table:
            assert KEY.fullmatch(key), f"{TABLES[language]}: {key!r} is not a key"
            assert "." in key, f"{TABLES[language]}: {key!r} names no part of the page"
    english, polish = read["en"][0], read["pl"][0]
    assert set(english) - set(polish) == set(), "the Polish table lacks keys"
    assert set(polish) - set(english) == set(), "the English table lacks keys"
    # The same order in both, so that the two files can be read side by side.
    assert read["en"][1] == read["pl"][1]


def test_a_table_is_one_frozen_object_and_imports_nothing() -> None:
    for name in TABLES.values():
        code = without_comments((STATIC / name).read_text(encoding="utf-8"))
        assert "import" not in code, f"{name} imports something"
        assert code.count("export ") == 1, f"{name} exports more than its table"
        assert "export const TEXT = Object.freeze({" in code
        assert "`" not in code, f"{name} holds a text that is worked out"


# The beginning of a message for an AI app: the person's own question is written after it,
# so it ends with the one space that stands between the two.
ENDS_WITH_A_SPACE = {"connect.ask.start"}


def test_a_text_is_plain_text_with_the_quotation_marks_of_its_language() -> None:
    for language, table in tables().items():
        assert set(table) >= ENDS_WITH_A_SPACE
        for key, value in table.items():
            for text in texts(value):
                where = f"{TABLES[language]} {key}"
                if key in ENDS_WITH_A_SPACE:
                    assert text == text.strip() + " ", f"{where} must end with one space"
                    text = text.strip()
                assert text == text.strip(), f"{where} begins or ends with a space"
                assert text, f"{where} is empty"
                assert "\n" not in text, where
                assert "  " not in text, f"{where} holds two spaces"
                # No markup: a link or a button is an element of its own, after the sentence.
                assert "<" not in text, f"{where} holds markup"
                assert ">" not in text, f"{where} holds markup"
                # Curly marks, those of the language: English opens with U+201C, Polish with U+201E.
                assert '"' not in text, f"{where} holds a straight quotation mark"
                assert "'" not in text, f"{where} holds a straight apostrophe"
                foreign = "„" if language == "en" else "“"
                assert foreign not in text, f"{where} opens a quotation in the other language's way"
                opened = text.count("“" if language == "en" else "„")
                assert opened == text.count("”"), f"{where}: a quotation does not close"


# What the scripts ask for. A quoted text in a script that begins like a key of the tables is
# a key: `t("pair.title")`, a key in a list or a map, a key chosen by a condition.
FIRST_WORDS = [
    "activity",
    "answer",
    "answers",
    "ask",
    "bar",
    "card",
    "common",
    "connect",
    "create",
    "custom",
    "demo",
    "disconnect",
    "docs",
    "group",
    "guide",
    "home",
    "how",
    "locked",
    "nav",
    "notice",
    "offline",
    "pair",
    "panel",
    "pro",
    "reauth",
    "remove",
    "row",
    "settings",
    "stuck",
    "tile",
]

# Keys a script builds from a beginning and a word of the app. Such a family counts as asked
# for only while a script holds that beginning in a text it completes (`prefix${...}`).
FAMILIES = (
    "row.stop.",
    "notice.",
    "connect.refused.say.1.",
    "connect.offer.say.",
    "connect.hand.status.",
    "connect.label.kind.",
    "disconnect.",
    "docs.error.",
    "ask.say.1.",
    "guide.",
)


def keys_asked_for() -> dict[str, set[str]]:
    """Every key a script names, with the scripts that name it."""
    asked: dict[str, set[str]] = {}
    for name, source in scripts().items():
        if name in TABLES.values():
            continue
        for text in re.findall(r'"((?:[^"\\\n]|\\.)*)"', without_comments(source)):
            if KEY.fullmatch(text) and "." in text and text.split(".")[0] in FIRST_WORDS:
                asked.setdefault(text, set()).add(name)
    return asked


def test_every_key_is_used_and_every_use_has_a_key() -> None:
    english = tables()["en"]
    assert {key.split(".")[0] for key in english} <= set(FIRST_WORDS), (
        "a key begins with a word this test does not look for in the scripts"
    )
    asked = keys_asked_for()
    for key, names in sorted(asked.items()):
        assert key in english, f"{sorted(names)} ask for {key!r}, which the tables lack"
    code = "\n".join(
        without_comments(source)
        for name, source in scripts().items()
        if name not in TABLES.values()
    )
    built = [family for family in FAMILIES if f"`{family}${{" in code]
    for key in english:
        assert key in asked or any(key.startswith(family) for family in built), (
            f"no script asks for {key!r}"
        )
    # A text is asked for through the one function, with its key written out or chosen from
    # keys that are written out; and what is handed to it is never put together from texts.
    for found in re.finditer(r"\bt\(\s*([\"`])([^\"`]*)\1", code):
        quote, text = found.groups()
        if quote == '"':
            assert text in english, f"t({text!r}) names no key"
        else:
            assert any(text.startswith(f"{family}${{") for family in FAMILIES), (
                f"t(`{text}`) builds a key of no listed family"
            )


def test_the_key_reader_tells_a_key_from_other_text() -> None:
    sample = (
        't("pair.title"); t(open ? "create.button.hide" : "create.button.show"); '
        'el("img", { src: "favicon.svg" }); const own = { wrong_code: "pair.error.wrong" }; '
        'toast("Note saved."); select(".page-body > .approval"); t(`docs.error.${reason}`);'
    )
    found = {
        text
        for text in re.findall(r'"((?:[^"\\\n]|\\.)*)"', sample)
        if KEY.fullmatch(text) and "." in text and text.split(".")[0] in FIRST_WORDS
    }
    assert found == {"pair.title", "create.button.hide", "create.button.show", "pair.error.wrong"}


def test_plural_forms_are_those_of_the_language() -> None:
    read = tables()
    for language, table in read.items():
        for key, value in table.items():
            if isinstance(value, str):
                continue
            assert tuple(value) == FORMS[language], (
                f"{TABLES[language]} {key} has the forms {tuple(value)}"
            )
            for form, text in value.items():
                assert "{n}" in text, f"{TABLES[language]} {key}.{form} does not name its number"
    plural = {
        language: {k for k, v in table.items() if not isinstance(v, str)}
        for language, table in read.items()
    }
    assert plural["en"] == plural["pl"], "a key has plural forms in one table only"
    # The page picks the form by the rule of the language, and by nothing of its own.
    reader = without_comments(scripts()["texts.js"])
    assert "new Intl.PluralRules(code)" in reader
    assert "found[plural(shown, values.n)] || found.other" in reader


def test_the_places_are_the_same_in_both_languages() -> None:
    read = tables()
    for key, value in read["en"].items():
        wanted = set(PLACE.findall(texts(value)[0]))
        for language, table in read.items():
            for text in texts(table[key]):
                assert set(PLACE.findall(text)) == wanted, (
                    f"{TABLES[language]} {key} has other places than {sorted(wanted)}: {text!r}"
                )
                # Nothing else stands in braces: a place the page could not fill.
                leftover = PLACE.sub("", text)
                assert "{" not in leftover.replace("${", ""), f"{TABLES[language]} {key}"


# -- the budget ---------------------------------------------------------------------

# The units of the simple interface: one thing a person sees at one time, with every beginning
# of a key its sentences may come from. A page cannot gain a third sentence under another name.
UNITS: dict[str, tuple[str, ...]] = {
    "pairing": ("pair",),
    "a page without a session": ("stuck",),
    "the passphrase": ("create",),
    "Home, the page": ("home.new", "home.connect"),
    "the approval card": ("card",),
    "the unfolded details of a card": ("card.details",),
    "the trial card": ("ask",),
    # What stands in the way of an answer, above the box that asks: one line of state and
    # the name of a command. It is no screen of its own and explains nothing in a sentence
    # of its own: it may hold none.
    "Answers, the part on Home": ("answers",),
    # The card with a model's answer. It carries a model's words, so three sentences stand
    # on it: that a model wrote this and can be wrong, that nothing was sent or recorded,
    # and, beside the source, who chose that sentence (THIRD_SENTENCE).
    "the answer card": ("answer",),
    "Documents, the page": ("docs",),
    'the sheet "Remove ...?"': ("remove",),
    "Activity, the page": ("activity",),
    "the details panel": ("panel",),
    "the connect sheet, offer": ("connect.offer",),
    "the connect sheet, done": ("connect.done",),
    "the connect sheet, on": ("connect.on",),
    "the connect sheet, as": ("connect.as",),
    "the connect sheet, no folder": ("connect.nofolder",),
    "the connect sheet, refused": ("connect.refused",),
    "the connect sheet, expands": ("connect.expands",),
    "the connect sheet, by hand": ("connect.hand",),
    'the sheet "Disconnect ...?"': ("disconnect",),
    'the sheet "Other app"': ("custom",),
    'the sheet "Other app", the texts of one app': ("custom.texts",),
    "Settings": ("settings",),
    "the passphrase sheet": ("reauth",),
    "the demo's note": ("demo",),
    "Locked": ("locked",),
    "not answering, the screen": ("offline",),
    "not answering, the bar": ("bar",),
}

# The third sentences of the simple interface, named and not hidden (section 1.2): the one
# of the approval card, and the one of the answer card, which says beside the source sentence
# that the app chose it and the model did not quote it.
THIRD_SENTENCE = ("card.say.3.nofit", "answer.say.3.source")

# Status texts that say where a pasted text goes: the named exception to "what is, never
# what to do".
STATUS_MAY_INSTRUCT = "connect.hand.status."

NOT_A_STATUS = re.compile(
    r"\b(because|so that|press|choose|quit|bo|więc|naciśnij|wybierz|zamknij)\b", re.I
)

# Keys that are a label in all but their name: the two languages of the switch.
LABEL_LIKE = {"common.lang.en", "common.lang.pl"}

# A line the owner sends on to an AI app: one sentence.
SENT_ON = {"ask.sample.question", "connect.ask.start"}

# How many words the English table may hold without the page "How it works" (section 1.2).
# 2,720 until the count of trial questions since the app was started got its line (7 words)
# and the sentence after a trial's "Release once" was made true (17 words for 16): 2,728.
# Then three sentences the connect sheets lacked, raised on purpose by what they add: a file
# that was written and could not be read back (14 words), a linked folder whose place the
# system would not tell (15), and a file that was being written while it was read (12).
# Then 105 more for what three readers of the finished page found missing or untrue, raised on
# purpose: nine texts that were not there (a passage that is its whole document, on the card
# and on the trial card, 13; a search without text of a document, in its row and its panel,
# 11; a passage's own length beside the length of what left, 11; the first moment of the demo,
# 17; a name the fourth tile does not take, 10; which of three texts to paste, 7; what a
# stopped row shows, 12), "Tell it: try again" in the line of a release that was not read yet
# (4), and 20 where a sentence was made true or plain at the cost of words.
# Then 2 more, on purpose: the answer to a name the fourth tile refuses says the whole rule,
# a letter first (14 words for 10), and a search that quoted nothing says that in its row and
# in its panel (2 words for 3, and 7 for 8): 2,876.
# Then 518 more for the answers of a model on this computer, raised on purpose by what that
# adds and by nothing else: 520 words in 51 texts, less 2. The answer card with its marks,
# the lines while the model works and what a question that brought no card says (270 words
# in the 30 keys under `answer.`); what keeps the model from answering, above the box (126
# in the 10 under `answers.`); the card "Answers" of Settings (112 in 10); and the locked
# screen's line for an answer that was being written (12). Two words fewer where Home's two
# counts lost the word "trial": with one window for the box and the trial they count every
# question. The long explanations of all this stand under "How it works", which has no
# budget.
# Then 7 more, on purpose, for a model for each language (decision P2.7): the card "Answers"
# of Settings names the languages of the questions each model answers, under a label of two
# words and in one of three values ("English", "Polish", "English and Polish").
WORDS_AT_MOST = 3401


def unit_of(stem: str) -> list[str]:
    """The units a sentence belongs to, by the part of its key before ``.say.``."""
    found = [unit for unit, stems in UNITS.items() if stem in stems]
    if found:
        return found
    if re.fullmatch(r"notice\.[a-z0-9_]+", stem):
        return [f"the notice {stem}"]
    if re.fullmatch(r"guide\.[a-z]+", stem):
        return [f"the demo's card, {stem}"]
    return []


def test_the_text_budget() -> None:
    read = tables()
    english = read["en"]
    said: dict[str, set[tuple[str, int]]] = {}
    for key in english:
        if key.startswith("how.") or ".say." not in key:
            continue
        stem, _, rest = key.partition(".say.")
        number = rest.split(".")[0]
        assert number.isdigit(), f"{key} does not number its sentence"
        # The second sentence of the demo's card is one for every moment of it.
        units = unit_of(stem) if stem != "guide" else ["the demo's card, its second sentence"]
        assert units, f"{key} is a sentence of no unit this test knows"
        if key not in THIRD_SENTENCE:
            assert int(number) in (1, 2), f"{key} is a third sentence"
        for unit in units:
            said.setdefault(unit, set()).add((stem, int(number)))
    for unit, held in said.items():
        allowed = 3 if unit in ("the approval card", "the answer card") else 2
        if unit == "Answers, the part on Home":
            allowed = 0
        if unit.startswith("the demo's card, guide."):
            allowed = 1  # with the card's second sentence: two
        if unit == "the demo's card, guide.watch":
            # The first moment shows no command yet, so the card's second sentence is not
            # there: it has a second one of its own, about rows that appear without a yes.
            allowed = 2
        assert len(held) <= allowed, f"{unit} has {len(held)} sentences: {sorted(held)}"
    for language, table in read.items():
        for key, value in table.items():
            if key.startswith("how."):
                continue  # the one page without a budget
            what = kind(key)
            where = f"{TABLES[language]} {key}"
            for text in texts(value):
                if key.split(".")[0] in ("row", "tile", "nav"):
                    assert words(text) <= 12, f"{where} has {words(text)} words"
                    assert ". " not in text, f"{where} is more than one line"
                if what == "say":
                    assert text[-1] in ".?:", f"{where} does not end as a sentence"
                    assert ". " not in text, f"{where} is two sentences"
                    assert ";" not in text, f"{where} joins two statements with a semicolon"
                    assert words(text) <= 20, f"{where} has {words(text)} words"
                elif (
                    what in ("title", "label", "button", "placeholder", "chip") or key in LABEL_LIKE
                ):
                    assert not text.endswith("."), f"{where} ends with a full stop"
                    assert words(text) <= 8, f"{where} has {words(text)} words"
                elif what == "status":
                    assert sentences(text) <= 1, f"{where} is more than one sentence"
                    if not key.startswith(STATUS_MAY_INSTRUCT):
                        found = NOT_A_STATUS.search(text)
                        assert found is None, f"{where} explains or instructs: {found.group(0)!r}"
                elif what in ("result", "error"):
                    assert sentences(text) <= 2, f"{where} is more than two sentences"
                elif key in SENT_ON:
                    assert sentences(text) <= 1, f"{where} is more than one sentence"
                else:
                    assert key.split(".")[0] in ("row", "tile", "nav"), (
                        f"{where} is of no kind the budget knows"
                    )
    counted = sum(
        words(value if isinstance(value, str) else value["other"])
        for key, value in english.items()
        if not key.startswith("how.")
    )
    assert counted <= WORDS_AT_MOST, f"the English table holds {counted} words"


def test_the_budget_rules_do_catch_what_they_name() -> None:
    assert kind("card.details.say.1.each") == "say"
    assert kind("home.new.card1.button.sample") == "button"
    assert kind("card.status.asked.times") == "status"
    assert kind("common.lang.en") is None
    assert sentences("Released once for a, until 18:00. Tell it: “try again”.") == 2
    assert sentences("Sealing…") == 1
    assert sentences("It was not released; nothing left.") == 1
    assert NOT_A_STATUS.search("It waits because this app asks.")
    assert NOT_A_STATUS.search("Czeka, bo ta aplikacja pyta.")
    assert NOT_A_STATUS.search("Zamknij aplikację.")
    assert NOT_A_STATUS.search("Nobody can reset it.") is None
    assert unit_of("card") == ["the approval card"]
    assert unit_of("notice.no_sdk") == ["the notice notice.no_sdk"]
    assert unit_of("somewhere.else") == []


# -- what must stand word for word --------------------------------------------------

# The key and its English text, exactly as the specification has it. For the Polish table
# the test pins that each key is there and is not the English text: the Polish texts join
# this list word for word once a person who writes Polish for a living has read the table.
REQUIRED_TEXTS = {
    "create.say.1": "It locks your documents on this computer.",
    "create.say.2": "Nobody can reset it: a lost passphrase is a lost vault.",
    "card.say.1": "Once released, this text is sent to {destination} and cannot be recalled.",
    "card.say.2": ("The name “{app}” is a label: {product} cannot check which program is asking."),
    "card.result.yes": "Released once for {app}, until {time}. Tell it: “try again”.",
    "ask.say.1": "An AI app would get only this passage, and only if you say yes.",
    "ask.say.1.connect": (
        "An app you connect on Home would get only this passage, and only after your yes."
    ),
    "ask.say.1.read": "{apps} can read this passage without asking you, inside the limits you set.",
    "ask.say.1.none": "No app can ask for this document yet.",
    "ask.say.2": "This is a trial on this computer: nothing is sent and nothing is recorded.",
    "home.new.say.1": (
        "An app you connect here gets one short passage of a document at a time, "
        "only after your yes."
    ),
    "docs.say.1": (
        "A sealed copy goes into the vault, and the file you add stays where it was, not encrypted."
    ),
    "docs.say.2": (
        "Text that {app} receives from your documents is sent to {destination} "
        "and cannot be recalled."
    ),
    "docs.say.2.general": (
        "Text that an app receives from your documents is sent to the company behind the app "
        "and cannot be recalled."
    ),
    "remove.say.2": "Its files are deleted, not shredded, and backups keep what they have.",
    "panel.say.1": "This text is with {destination} now.",
    "panel.say.2": "{product} cannot take it back.",
    "connect.offer.say.2": (
        "Each passage waits for your yes, and what you release is sent to {destination} "
        "and cannot be recalled."
    ),
    "connect.offer.say.2.read": (
        "{label} can read without asking you, and what it gets is sent to {destination} "
        "and cannot be recalled."
    ),
    "connect.offer.say.2.groups": (
        "In Settings you choose what {label} may ask for, and what it gets goes to {destination} "
        "and cannot be recalled."
    ),
    "connect.done.say.1": "Quit {label} and open it again.",
    "connect.done.status.tried": "Written and read back; not tried with {label} itself.",
    "connect.hand.say.1": "Put this text into {path} yourself: it holds no passphrase and no key.",
    "custom.say.1": (
        "You paste a short text into your app\u2019s MCP settings yourself, "
        "and {product} writes nothing there."
    ),
    "custom.say.2": (
        "Text that {name} receives from your documents is sent to {destination} "
        "and cannot be recalled."
    ),
    "pair.say.2": "Anyone who can read that terminal can pair.",
    "home.connect.say.1": (
        "Only apps installed on this computer can be connected, "
        "not websites, phone apps or Grok Bot."
    ),
    "settings.say.1": "These six pages have every setting, and they are in English for now.",
    "how.connect.6": (
        "Where each app keeps its settings is taken from its maker\u2019s own pages; "
        "none of this was tried with the apps themselves."
    ),
    # The three sentences of the answer card: that a model wrote this and can be wrong, that
    # nothing was sent or recorded, and who chose the sentence under "Source".
    "answer.say.1": (
        "A small model on this computer wrote this from the passages below, and it can be wrong."
    ),
    "answer.say.2": "Nothing was sent and nothing was recorded.",
    "answer.say.3.source": (
        "The app picked this sentence from the passages, and the model did not quote it."
    ),
}

# What a press on "Release once" under a trial says, word for word. It must not say that the
# text "would now be with" a provider: after a real release nothing has left until the app
# asks again. And it says first that nothing was released: beside a real line "may read
# passage 1 once", a sentence that began "A connected app could now read this text" was
# taken for a fact about the app that is connected.
AFTER_A_TRIAL_YES = (
    "Nothing was released: this was a trial. "
    "A real request would now let the app read this text once."
)
# The two counts of Home. They said "trial questions" until a question to the model on this
# computer was counted in the same window as a trial: now they count both, and say "questions".
TRIAL_COUNTS = {
    "ask.status.count": "{n} questions since the vault was unlocked.",
    "ask.status.count.start": "{n} questions since {product} was started.",
}

# Three sentences of the connect sheets that say what the app's answer says and no more: the
# file was written and could not be read back; the folder is a link and the system did not
# say where to; the file was being written or replaced while it was read.
SAID_OF_A_SETTINGS_FILE = {
    "connect.status.unread": "The file was written, but the system did not let it be read back.",
    "connect.refused.say.1.linked.unknown": (
        "The settings folder {folder} is a link, and {product} does not write through a link."
    ),
    "connect.refused.say.1.busy": (
        "{path} was being changed while it was read, so {product} changes nothing."
    ),
}

# What a row and its panel say of a search whose record lists no stretch of a document, in
# both languages. "No document text" and "This answer held no text of your documents." stood
# over an answer that named a document by its title, where the group shows titles to apps.
# What they say now is true of such an answer too: it quoted nothing.
QUOTED_NOTHING = {
    "row.status.notext": ("nothing quoted", "bez cytatów"),
    "panel.say.1.notext": (
        "This answer quoted nothing from your documents.",
        "Ta odpowiedź nie cytowała niczego z Twoich dokumentów.",
    ),
}

# The answer to a name the fourth tile does not take. The name is a letter, then lower-case
# letters, digits and hyphens: "2do" and "-a" are made of nothing else, and were answered
# "Use lower-case letters a to z, digits and hyphens".
NAME_REFUSED = (
    "Start with a letter a\u2013z, then lower-case letters, digits and hyphens, "
    "for example my-cursor.",
    "Zacznij od litery a\u2013z, a dalej używaj małych liter, cyfr i łączników, "
    "na przykład my-cursor.",
)

# Polish sentences as a second reader of the Polish corrected them: a pronoun got its noun, a
# negated sentence its "ani", and one that could be read two ways was turned round and got
# back the "yet" its English has.
POLISH_AS_CORRECTED = {
    "custom.texts.say.1": "Użyj tego tekstu, o który prosi Twoja aplikacja.",
    "connect.nofolder.say.2": (
        "Strony internetowej ani aplikacji na telefon nie da się połączyć, "
        "tylko program zainstalowany tutaj."
    ),
    "connect.refused.say.1.not_ready": (
        "Aplikacje jeszcze się nie połączą: program {product} nie jest zainstalowany "
        "we własnym środowisku albo powód podaje komunikat na stronie Start."
    ),
}

# Keys the tests name that belong to a part of the page no stage has built yet. Each stage
# took out what it built; the last part, Home with its tiles and sheets, is built, and the set
# is empty.
NOT_BUILT_YET: set[str] = set()


def built(key: str, table: dict[str, Value]) -> bool:
    """Whether a key the tests name is in the tables: it is, unless it is listed as not built."""
    if key in NOT_BUILT_YET:
        assert key not in table, f"{key} is in the tables: take it out of NOT_BUILT_YET"
        return False
    assert key in table, f"the tables lack {key}"
    return True


def test_the_required_texts_are_there_word_for_word() -> None:
    read = tables()
    assert not NOT_BUILT_YET, "every part of the page is built: no key may be left out"
    for key, text in REQUIRED_TEXTS.items():
        if not built(key, read["en"]):
            continue
        assert read["en"][key] == text, key
        assert isinstance(read["pl"][key], str), key
        assert read["pl"][key] != text, f"{key} is not translated"
    # Where the decision is made: the caller's own name for itself is said to be unverified,
    # and a release names the answer the owner then gives the app.
    assert "unverified" in str(read["en"]["card.status.claimed"])
    assert "niesprawdzone" in str(read["pl"]["card.status.claimed"])
    assert read["en"]["card.button.no"] == "Don\u2019t release"
    assert read["en"]["card.button.yes"] == "Release once"
    # When the owner closes the sheet that asks for the passphrase, nothing was changed.
    assert read["en"]["common.error.cancelled"] == "Nothing was changed."
    assert read["en"]["remove.say.1"].startswith("Apps can no longer search or read it")
    # A screen for an app that stopped promises nothing about itself: a new start has a new
    # address unless a port was named, and this page would ask at the old one for ever.
    assert read["en"]["offline.say.1"] == (
        "Start {product} again in a terminal, then open the address it prints."
    )
    for language, table in read.items():
        for key, value in table.items():
            for text in texts(value):
                for promise in ("by itself", "continues", "sama wróci", "samoczynnie"):
                    if key.startswith(("offline.", "bar.")):
                        assert promise not in text, f"{TABLES[language]} {key} promises: {promise}"


def test_what_a_trial_says_after_a_yes_and_of_its_counts() -> None:
    read = tables()
    assert read["en"]["ask.result.yes"] == AFTER_A_TRIAL_YES
    for language, table in read.items():
        said = table["ask.result.yes"]
        assert isinstance(said, str)
        where = f"{TABLES[language]} ask.result.yes"
        # Two sentences, 20 words at most together, without a semicolon. The first says that
        # nothing was released, the second what a real request would have brought.
        assert (sentences(said), ";" in said) == (2, False), where
        assert words(said) <= 20, where
        for untrue in ("would now be with", "byłby już u", "is now with", "jest już u"):
            assert untrue not in said, f"{where} says that the text has left: {untrue}"
    assert read["pl"]["ask.result.yes"] != AFTER_A_TRIAL_YES
    assert str(read["en"]["ask.result.yes"]).startswith("Nothing was released: this was a trial.")
    assert str(read["pl"]["ask.result.yes"]).startswith("Nic nie udostępniono: to była próba.")
    # The two counts: since the unlock, and since the app was started. The same words but
    # for what they count from, with the number in each form.
    for key, text in TRIAL_COUNTS.items():
        english, polish = read["en"][key], read["pl"][key]
        assert isinstance(english, dict), key
        assert isinstance(polish, dict), key
        assert english["other"] == text, key
        assert english["one"] == text.replace("questions", "question"), key
        for form in (*english.values(), *polish.values()):
            assert form.startswith("{n} "), key
        assert all("pyta" in form and "próbn" not in form for form in polish.values()), key
        assert all("trial" not in form for form in english.values()), key
    assert all("{product}" in form for form in texts(read["pl"]["ask.status.count.start"]))
    assert all("{product}" not in form for form in texts(read["pl"]["ask.status.count"]))


def test_what_the_sheets_say_of_a_settings_file_in_three_cases() -> None:
    read = tables()
    for key, text in SAID_OF_A_SETTINGS_FILE.items():
        assert read["en"][key] == text, key
        for language, table in read.items():
            said = table[key]
            assert isinstance(said, str), key
            where = f"{TABLES[language]} {key}"
            # One sentence of at most 20 words, without a semicolon, whatever kind its key is.
            assert (sentences(said), ";" in said) == (1, False), where
            assert words(said) <= 20, where
            assert said.endswith("."), where
        assert read["pl"][key] != text, f"{key} is not translated"
    polish = read["pl"]
    # The glossary: a link is "dowiązanie", and the words for reading and writing a file are
    # those of the sentences beside them.
    assert "dowiązaniem" in str(polish["connect.refused.say.1.linked.unknown"])
    assert "odczyt" in str(polish["connect.refused.say.1.busy"])
    assert "zapisany" in str(polish["connect.status.unread"])
    # None of the three says what the other cases say.
    assert "{real}" not in str(read["en"]["connect.refused.say.1.linked.unknown"])
    assert "MiB" not in str(read["en"]["connect.refused.say.1.busy"])
    assert "read back" in str(read["en"]["connect.status.unread"])
    assert str(read["en"]["connect.done.status.tried"]).startswith("Written and read back")


def test_a_search_that_quoted_nothing_says_so_and_no_more() -> None:
    read = tables()
    for key, (english, polish) in QUOTED_NOTHING.items():
        assert read["en"][key] == english, key
        assert read["pl"][key] == polish, key
    # Neither says that the answer held no text or nothing of the documents: it can hold a
    # title, and it says which passages hold the words.
    for language, table in read.items():
        for key in QUOTED_NOTHING:
            said = str(table[key]).lower()
            for wider in ("no document text", "no text", "held", "bez tekstu", "nie zawiera"):
                assert wider not in said, f"{TABLES[language]} {key}: {wider}"


def test_a_name_the_fourth_tile_refuses_is_told_the_whole_rule() -> None:
    read = tables()
    assert (read["en"]["custom.error.name"], read["pl"]["custom.error.name"]) == NAME_REFUSED
    # The rule is the page's own pattern, and the example in the answer is a name it takes.
    connect = (STATIC / "connect.js").read_text(encoding="utf-8")
    assert "const NAME_PATTERN = /^[a-z][a-z0-9-]{0,31}$/;" in connect
    for said in NAME_REFUSED:
        example = said.rstrip(".").split()[-1]
        assert re.fullmatch(r"[a-z][a-z0-9-]{0,31}", example), said
    assert NAME_REFUSED[0].startswith("Start with a letter ")
    assert NAME_REFUSED[1].startswith("Zacznij od litery ")


def test_polish_sentences_read_as_their_second_reader_corrected_them() -> None:
    read = tables()
    polish = read["pl"]
    for key, text in POLISH_AS_CORRECTED.items():
        assert polish[key] == text, key
        assert words(text) <= 20, key
    # "czeka, aż" is the pair, and "wtedy" opens the sentence.
    works = str(polish["how.works.4"])
    assert works.startswith(
        "Wtedy każdy fragment czeka, aż naciśniesz „Udostępnij raz”, "
        "a najpierw widzisz jego dokładny tekst; "
    )
    assert "wtedy, aż" not in works
    # On this page "wiersz" is the row one presses: what is added around a passage is not
    # called so. Each form has its own form of "znak".
    assert polish["panel.status.both"] == {
        form: f"{{n}} {noun} z Twojego dokumentu, {{total}} razem z tym, co dopisuje {{product}}"
        for form, noun in (
            ("one", "znak"),
            ("few", "znaki"),
            ("many", "znaków"),
            ("other", "znaku"),
        )
    }
    assert "wiersz" not in "".join(texts(polish["panel.status.both"]))
    # The same place in English, unchanged.
    assert read["en"]["panel.status.both"] == {
        "one": "{n} character of your document, {total} with the lines {product} adds",
        "other": "{n} characters of your document, {total} with the lines {product} adds",
    }


# -- the Polish ---------------------------------------------------------------------

# Every form of the informal "you", which the page writes with a capital. ("Ci" is not here:
# in lower case it is also the ordinary word for "those".)
YOU_FORMS = [
    "ty",
    "ciebie",
    "cię",
    "tobie",
    "tobą",
    "twój",
    "twoja",
    "twoje",
    "twojego",
    "twojej",
    "twojemu",
    "twoim",
    "twoją",
    "twoich",
    "twoimi",
]


def test_the_glossary_holds() -> None:
    polish = tables()["pl"]
    everything = "\n".join(text for value in polish.values() for text in texts(value))
    lower = everything.lower()
    assert "sejf" in lower
    assert "skarbiec" not in lower
    assert "hasło" in lower
    assert "fraza" not in lower
    assert "frazę" not in lower
    assert "fragment" in lower
    assert "rejestr" in lower
    for key, value in polish.items():
        if key != "how.cannot.7":
            for text in texts(value):
                assert "dziennik" not in text.lower(), f"{key} calls the record a log"
    pinned = {
        "card.button.yes": "Udostępnij raz",
        "card.button.no": "Nie udostępniaj",
        "home.wait.title": "Czeka na Ciebie",
    }
    for key, text in pinned.items():
        if built(key, polish):
            assert polish[key] == text, key
    # The informal "you" is written with a capital wherever it stands.
    for key, value in polish.items():
        for text in texts(value):
            for word in re.findall(r"[^\W\d_]+", text):
                assert word not in YOU_FORMS, f"{key} writes {word!r} without its capital"
    # A tile is named Claude or Grok, and the demo plays an app: no verb about either may take
    # a gender, unless the word "aplikacja" stands before it.
    for key, value in polish.items():
        if not key.startswith(("tile.status.", "guide.")):
            continue
        for text in texts(value):
            for found in re.finditer(r"[^\W\d_]+(?:ła|łaby)\b", text):
                assert "aplikacja" in text[: found.start()].lower(), (
                    f"{key} gives a name a gender: {found.group(0)!r}"
                )


def test_the_products_name_needs_no_ending() -> None:
    # A name that is put into a Polish sentence is never bent. So the product's name never
    # stands directly after a preposition that would need an ending on it: a noun carries the
    # ending ("do programu {product}").
    after = re.compile(r"(?<![^\W\d_])(z|ze|do|od|bez|dla|u|przez)\s+\{product\}", re.I)
    for key, value in tables()["pl"].items():
        for text in texts(value):
            found = after.search(text)
            assert found is None, f"{key}: {found.group(0) if found else ''!r}"
    assert after.search("prośby trafiają do {product}.")
    assert after.search("Z {product} nic nie wychodzi.")
    assert after.search("trafiają do programu {product}.") is None
    assert after.search("w którym działa {product}.") is None


# -- what is said about other programs, and what is claimed ------------------------

# The keys whose text says what another program does or reads. Nobody tried this app with any
# of those programs, so this is the whole list, and each of them is a sentence somebody read.
ABOUT_OTHER_PROGRAMS = {
    "connect.offer.say.1.add",
    "connect.offer.say.1.new",
    "connect.offer.say.1.replace",
    "connect.offer.say.1.gone",
    "connect.done.say.1",
    "connect.done.say.1.session",
    "connect.done.say.2",
    "connect.on.say.1",
    "connect.on.say.1.session",
    "connect.on.status.off",
    "connect.as.say.1",
    "connect.nofolder.say.1",
    "connect.nofolder.say.2",
    "connect.expands.say.1",
    "connect.refused.say.1.moved",
    "home.connect.say.1",
    "how.connect.4",
    "how.connect.6",
    "how.connect.7",
    "how.connect.8",
    "how.connect.11",
}

# Where the name of another company's product may stand besides: on a tile, and in two texts.
MAY_NAME_A_PRODUCT = {"how.connect.1", "custom.label.claudecode"}

OTHER_PRODUCTS = re.compile(r"\b(Claude|ChatGPT|Grok|Codex)\b")

# What no text may say of another program, in either language.
NOBODY_CHECKED = (
    "is connected",
    "works with",
    "tested with",
    "jest połączona",
    "jest połączony",
    "współpracuje z",
    "przetestowan",
)


def test_what_is_said_about_other_programs() -> None:
    read = tables()
    for language, table in read.items():
        for key, value in table.items():
            for text in texts(value):
                lower = text.lower()
                for phrase in NOBODY_CHECKED:
                    assert phrase not in lower, f"{TABLES[language]} {key} says {phrase!r}"
                if key in ABOUT_OTHER_PROGRAMS | MAY_NAME_A_PRODUCT or key.startswith("tile."):
                    continue
                found = OTHER_PRODUCTS.search(text)
                assert found is None, (
                    f"{TABLES[language]} {key} names {found.group(0) if found else ''}"
                )
    # The two texts that say nothing was tried with the apps are in both tables.
    for key in ("how.connect.6", "connect.done.status.tried"):
        if built(key, read["en"]):
            assert key in read["pl"]


# What "How it works" says of the products that cannot be connected. By its maker's pages
# Grok Bot works on a computer in the cloud, and they place that computer in the cloud of
# another company than the one this project names for Grok: the sentence says "in the cloud"
# and whose cloud it is of none of the four.
IN_THE_CLOUD = {
    "en": (
        "Claude and ChatGPT on the web or a phone, Grok on the web or a phone and Grok Bot "
        "work in the cloud and cannot be connected to a program on this computer."
    ),
    "pl": (
        "Claude i ChatGPT w przeglądarce lub na telefonie, Grok w przeglądarce lub na telefonie "
        "i Grok Bot działają w chmurze i nie da się ich połączyć z programem na tym komputerze."
    ),
}


def test_no_text_says_whose_cloud_grok_bot_works_in() -> None:
    read = tables()
    for language, table in read.items():
        assert table["how.connect.8"] == IN_THE_CLOUD[language], language
        named = [key for key, value in table.items() if "Grok Bot" in "".join(texts(value))]
        assert named == ["home.connect.say.1", "how.connect.8"], language
        for key in named:
            said = str(table[key])
            for whose in ("makers\u2019 cloud", "maker\u2019s", "xAI", "chmurach", "producent"):
                assert whose not in said, f"{TABLES[language]} {key}: {whose}"


# -- answers of a model on this computer --------------------------------------------

# Keys with plural forms that the answers brought: a vault with one short document has one
# passage, and the last minute before the passphrase is asked for again is one minute.
ANSWER_PLURALS = {"answer.status.left": "minutes", "answer.button.passages": "passages"}

# The keys of everything the page says about answers of a model.
ABOUT_ANSWERS = ("answer.", "answers.", "settings.answers.", "how.answers.")

# What may not be said of the model or of its test, in either language: that an adapter is in
# use (none is loaded), and that people marked the test answers (AI models did).
NOT_SAID_OF_ANSWERS = (
    r"\badapter",
    r"\bfine-?tun",
    r"\btaught\b",
    r"\btrained on your\b",
    r"\bpeople marked\b|\ba person marked\b|\bmarked by (?:a person|people|hand)\b",
    r"\bnauczon",
    r"\bdostrojon",
    r"\bludzie ocenili\b|\bocenion[ey] przez ludzi\b|\bocenił człowiek\b",
)


def test_the_plural_forms_of_the_answers_have_a_form_for_one() -> None:
    read = tables()
    for key, many in ANSWER_PLURALS.items():
        english, polish = read["en"][key], read["pl"][key]
        assert isinstance(english, dict), key
        assert isinstance(polish, dict), key
        assert many in english["other"], key
        assert many not in english["one"], f"{key} says {many!r} of one"
        assert len(set(polish.values())) >= 2, f"{key} has one Polish form for every number"


def test_what_the_page_says_of_the_model_and_of_its_test() -> None:
    read = tables()
    english, polish = read["en"], read["pl"]
    for language, table in read.items():
        for key, value in table.items():
            for text in texts(value):
                for pattern in NOT_SAID_OF_ANSWERS:
                    found = re.search(pattern, text, re.I)
                    assert found is None, f"{TABLES[language]} {key}: {text!r}"
    assert re.search(NOT_SAID_OF_ANSWERS[0], "Written with your adapter.", re.I)
    assert re.search(NOT_SAID_OF_ANSWERS[4], "Two people marked the answers.", re.I)
    # The counts are said with the three numbers of the model that answers, never with fewer:
    # how many it answered correctly, how many wrongly, and how many answers it invented.
    for key in ("settings.answers.status.counts", "how.answers.2"):
        for table in (english, polish):
            said = table[key]
            assert isinstance(said, str), key
            assert set(re.findall(r"\{([a-z]+)\}", said)) == {"right", "wrong", "invented"}, key
    counts = str(english["settings.answers.status.counts"])
    assert counts.startswith("On our 90 test questions about invented documents: ")
    # Who marked the test answers is said once, under "How it works", and as it was.
    assert english["how.answers.3"] == (
        "The answers in that test were read and marked by AI models working for this project, "
        "not by people."
    )
    assert "modele AI" in str(polish["how.answers.3"])
    # Whether this computer was checked: one wording on Settings, and the card's own.
    assert english["answer.status.unchecked"] == "Not yet checked on this computer."
    assert english["settings.answers.status.checked"] == (
        "Checked on this computer on {date}: passed."
    )
    assert str(english["answer.status.checked"]).startswith("Checked here on {date}: ")
    # One text for a Mac and for any other computer.
    assert english["answers.status.nogpu"] == (
        "The model runs without this computer\u2019s graphics processor."
    )
    # A file in a folder another account can change has words of its own, and they explain,
    # so their key is of the kind that may; a file that is not the measured one keeps its own.
    assert english["answers.result.unsafe"] == (
        "The folder of the model file can be changed by another account, so the file is not used."
    )
    assert polish["answers.result.unsafe"] == (
        "Folder pliku modelu może zmienić inne konto, więc plik nie jest używany."
    )
    assert english["answers.status.wrongfile"] == (
        "The model file is not the one that was measured and is not used."
    )
    # No text of the tables names a command, an address or an installer for answers: the one
    # command the page shows is a value of the app's state, under a label that says where it
    # is run.
    for language, table in read.items():
        for key, value in table.items():
            if not key.startswith(ABOUT_ANSWERS):
                continue
            for text in texts(value):
                assert "this Mac" not in text, f"{TABLES[language]} {key}"
                for word in ("wdva", "pip ", "uv ", "http", "github", "huggingface"):
                    assert word not in text.lower(), f"{TABLES[language]} {key} names {word!r}"


# Claims the product cannot back, in Polish.
FORBIDDEN_CLAIMS_POLISH = [
    r"gwarant",
    r"100\s*%",
    r"w pełni bezpieczn",
    r"nie do złamania",
    r"anonimow",
    r"zgodn\w* z RODO",
    r"nigdy nie opuszcza",
    r"zna Twoje dokumenty",
    r"sprawdzona odpowiedź",
    r"nigdy fragmenty",
]


def test_no_claim_in_either_language() -> None:
    read = tables()
    for language, claims in (("en", FORBIDDEN_CLAIMS), ("pl", FORBIDDEN_CLAIMS_POLISH)):
        for key, value in read[language].items():
            for text in texts(value):
                for claim in claims:
                    found = re.search(claim, text, re.I)
                    assert found is None, (
                        f"{TABLES[language]} {key} says {found.group(0) if found else ''!r}"
                    )
    assert re.search(FORBIDDEN_CLAIMS_POLISH[5], "Zgodny z RODO.", re.I)
    assert re.search(FORBIDDEN_CLAIMS_POLISH[6], "Tekst nigdy nie opuszcza komputera.", re.I)
