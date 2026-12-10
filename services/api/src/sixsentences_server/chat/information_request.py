"""Recognise a chat message that asks to learn about a topic.

A conversation without any source must search before it answers such a
request. The check reads only the instruction the user typed, never pasted
text, quotations or code, and it looks for a question or an explanation
request at the start of a sentence, so an incidental word later in a message
does not turn small talk, a rewrite request or a product question into
research.
"""

import re

_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)
_QUOTED_LINE = re.compile(r"(?m)^[ \t]*>.*$")
_QUOTED_SPAN = re.compile(r"[\"“„«»”][^\"“„«»”\n]{1,2000}[\"“”»«]")
_LEADING_NOISE = re.compile(r"^[^\w]+")
_SENTENCE = re.compile(r"[^.!?:\n]+[.!?:]*")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")

_PASTED_MATERIAL = re.compile(
    r"^\s*(?:bitte\s+)?(?:(?:ü|ue)bersetz\w*|translate|fass\w*|zusammenfass\w*|"
    r"summari[sz]e|k(?:ü|ue)rz\w*|shorten|korrigier\w*|correct|proofread|formulier\w*|"
    r"rephrase|paraphrase|(?:ü|ue)berarbeit\w*|rewrite|edit|redigier\w*)\b[^:\n]{0,160}:",
    re.IGNORECASE,
)
_GREETING = re.compile(
    r"^(?:hi|hallo|hello|hey|moin|servus|gr(?:ü|ue)(?:ß|ss)\s+dich|"
    r"guten\s+(?:morgen|tag|abend)|good\s+(?:morning|afternoon|evening))\b[\s,!.:;]*",
    re.IGNORECASE,
)
_ACKNOWLEDGEMENT = re.compile(
    r"^(?:danke\w*|vielen\s+dank|thanks|thank\s+you|thx|ok(?:ay)?|super|perfe[ck]t\w*|"
    r"great|cool|nice|toll|prima|klasse|alles\s+klar|gut|top|sehr\s+gut)\b",
    re.IGNORECASE,
)
_SMALL_TALK = re.compile(
    r"\b(?:wie\s+geht(?:'?s|\s+es\b)|how\s+are\s+you|how'?s\s+it\s+going|what'?s\s+up|"
    r"wer\s+bist\s+du|who\s+are\s+you|was\s+machst\s+du|what\s+are\s+you\s+doing)\b",
    re.IGNORECASE,
)
_PRODUCT_HOW_TO = re.compile(
    r"\b(?:how|where|wie|wo)\b.{0,40}\b(?:i|ich|we|wir|man)\b.{0,60}\b(?:upload\w*|"
    r"hochlad\w*|hochgelad\w*|pdfs?|library|bibliothek|projekt\w*|projects?|settings?|"
    r"einstellung\w*|account|konto|passw(?:or[dt])\w*|zotero|citavi|workspace|"
    r"arbeitsbereich|sixsentences|chats?|umfrage\w*|surveys?|writer|dark\s+mode|"
    r"theme|sprache|language)\b",
    re.IGNORECASE,
)
_LEAD_IN = re.compile(
    r"^(?:(?:kannst|k(?:ö|oe)nntest|w(?:ü|ue)rdest)\s+du(?:\s+mir)?(?:\s+bitte)?(?:\s+mal)?"
    r"(?:\s+(?:sagen|erz(?:ä|ae)hlen))?|(?:wei(?:ß|ss)t|kennst)\s+du|"
    r"ich\s+(?:m(?:ö|oe)chte|w(?:ü|ue)rde\s+gerne?|will)\s+wissen|ich\s+frage\s+mich|"
    r"(?:bitte\s+)?sag\s+mir|(?:can|could|would)\s+you(?:\s+please)?(?:\s+tell\s+me)?|"
    r"do\s+you\s+know|i\s+wonder|i(?:\s+would|['’]d)\s+like\s+to\s+know|"
    r"i\s+want\s+to\s+know|(?:please\s+)?tell\s+me)(?=\W|$)[\s,:]*",
    re.IGNORECASE,
)
_QUESTION_WORD = re.compile(
    r"^(?:was|wie|warum|wieso|weshalb|weswegen|welche[nmrs]?|wer|wen|wem|wessen|wo|wann|"
    r"wozu|inwiefern|inwieweit|wo(?:r)?(?:f(?:ü|ue)r|mit|durch|her|hin|um|auf|aus|in|von|"
    r"an|bei|gegen|nach|(?:ü|ue)ber|vor)|what|why|which|who|whom|whose|where|when|how)\b",
    re.IGNORECASE,
)
_NOT_A_QUESTION = re.compile(
    r"^(?:what\s+an?\b|wie\s+(?:immer|gesagt|besprochen|oben|erw(?:ä|ae)hnt|gewohnt)\b|"
    r"as\s+(?:always|usual|mentioned|said)\b)",
    re.IGNORECASE,
)
_EXCLAMATION = re.compile(r"^was\s+f(?:ü|ue)r\b", re.IGNORECASE)
_EXPLAIN = re.compile(
    r"\b(?:erkl(?:ä|ae)r\w*|beschreib\w*|definier\w*|erz(?:ä|ae)hl\w*|explain\w*|describe\w*|"
    r"define\w*|(?:give|gib)\s+(?:me|mir)\s+(?:an?|einen|eine)\s+(?:overview|introduction|"
    r"summary|(?:ü|ue)berblick|einf(?:ü|ue)hrung)|(?:ü|ue)berblick\w*|overview)\b",
    re.IGNORECASE,
)
_GERMAN_QUESTION_VERB = re.compile(
    r"^(?:ist|sind|war|waren|gibt|gab|kann|k(?:ö|oe)nnen|hat|haben|wird|werden|wurde|wurden|"
    r"soll|sollte|sollten|muss|m(?:ü|ue)ssen|darf|lohnt|eignet|funktioniert|unterst(?:ü|ue)tzt|"
    r"braucht|ben(?:ö|oe)tigt|bedeutet|hei(?:ß|ss)t|gilt|existiert|verwendet|nutzt)\b",
    re.IGNORECASE,
)
_ENGLISH_QUESTION_VERB = re.compile(
    r"^(?:is|are|was|were|does|do|did|has|have|had|can|could|will|would|should|may|might|"
    r"must)\b(?!\s+you\b)",
    re.IGNORECASE,
)
_NON_TOPIC_WORDS_TEXT = """
    ich du er sie es wir ihr mir mich dir dich uns euch ihm ihn man das dies diese dieser
    dieses diesen diesem der die den dem des ein eine einen einem einer eines i you he she
    it we they me us him her them this that these those there a an the ist sind war waren
    bin bist hat haben hast wird werden kann kannst is are was were be been do does did have
    has had can could will would should nochmal noch einmal mal bitte einfacher kürzer
    kuerzer genauer ausführlicher ausfuehrlicher besser anders kurz so alles richtig korrekt
    wahr again simpler simply more in detail details briefly please shorter better
    differently right correct true all then dann jetzt now eigentlich really wirklich also
    too auch und and meinst meint meinen denkst glaubst sagst sagen gesagt mean meant think
    say said gemacht getan done mit für fuer with for about of zu to wie warum wieso what
    why how mehr etwas über ueber darüber darueber dazu davon something anything
    """
_NON_TOPIC_WORDS = frozenset(_NON_TOPIC_WORDS_TEXT.split())


def _instruction_text(message: str) -> str:
    """Return what the user asked, without code, quotations or pasted material."""

    text = _QUOTED_LINE.sub(" ", _CODE.sub(" ", message))
    text = _LEADING_NOISE.sub("", text)
    if pasted := _PASTED_MATERIAL.match(text):
        return text[: pasted.end() - 1]
    if text[:1] in '"“„«»”':
        text = text[1:]
    return _QUOTED_SPAN.sub(" ", text)


def _has_topic(text: str) -> bool:
    """Whether the words name something other than the conversation itself."""

    return any(
        (len(word) > 1 or word.isupper()) and word.casefold() not in _NON_TOPIC_WORDS
        for word in _WORD.findall(text)
    )


def _asks_for_information(sentence: str) -> bool:
    """Classify one sentence of the instruction text."""

    sentence = _LEADING_NOISE.sub("", _GREETING.sub("", _LEADING_NOISE.sub("", sentence)))
    if (
        not sentence
        or _ACKNOWLEDGEMENT.match(sentence)
        or _SMALL_TALK.search(sentence)
        or _PRODUCT_HOW_TO.search(sentence)
    ):
        return False
    lead_in = _LEAD_IN.match(sentence)
    rest = _LEADING_NOISE.sub("", sentence[lead_in.end() :] if lead_in else sentence)
    if question := _QUESTION_WORD.match(rest):
        if _NOT_A_QUESTION.match(rest) or (
            _EXCLAMATION.match(rest) and not rest.rstrip().endswith("?")
        ):
            return False
        return _has_topic(rest[question.end() :])
    if explain := _EXPLAIN.match(rest):
        return _has_topic(rest[explain.end() :])
    if lead_in and (explain := _EXPLAIN.search(rest)):
        return _has_topic(rest[: explain.start()] + " " + rest[explain.end() :])
    if (verb := _GERMAN_QUESTION_VERB.match(rest)) and rest.rstrip().endswith("?"):
        return _has_topic(rest[verb.end() :])
    if verb := _ENGLISH_QUESTION_VERB.match(rest):
        return _has_topic(rest[verb.end() :])
    return False


def information_request(message: str) -> bool:
    """Whether the message asks to learn about a topic, not to chat.

    Such a request needs evidence before it is answered: a turn without any
    sources searches first, as a quick answer run does, instead of answering
    from the model's memory.
    """

    text = _instruction_text(message)
    return any(_asks_for_information(sentence) for sentence in _SENTENCE.findall(text))
