"""Reply and progress copy that never presents a Writer proposal as applied."""

import re

_WRITER_APPLIED_CLAIM = re.compile(
    r"\b(?:already\s+)?(?:applied|saved|published)\b|"
    r"\b(?:i|we)\s+(?:(?:have|has)\s+)?(?:already\s+)?"
    r"(?:rewrote|rewritten|revised|edited|updated|changed|inserted|replaced)\b|"
    r"\b(?:has|have|was|were)\s+(?:already\s+)?"
    r"(?:inserted|replaced|updated|rewritten|revised|edited|changed)\b|"
    r"\b(?:angewendet|gespeichert|veröffentlicht|veroeffentlicht)\b|"
    r"\b(?:ich|wir)\s+(?:habe|haben)\s+(?:(?:\S+\s+){0,6})?(?:bereits\s+)?"
    r"(?:neu\s+geschrieben|umgeschrieben|geändert|geaendert|überarbeitet|"
    r"ueberarbeitet|aktualisiert|ersetzt)\b|"
    r"\b(?:wurde|wurden|habe|haben)\s+(?:bereits\s+)?"
    r"(?:eingefügt|eingefuegt|ersetzt|aktualisiert|überarbeitet|ueberarbeitet|"
    r"übernommen|uebernommen)\b",
    re.IGNORECASE,
)
_WRITER_EVIDENCE_VERIFICATION_CLAIM = re.compile(
    r"\b(?:interview|transcript|transkript|source|evidence|quelle|evidenz)\w*\b"
    r"[^.!?]{0,100}\b(?:read|reread|reviewed|checked|verified|analysed|analyzed|"
    r"les(?:e|en|t)|gelesen|prüf\w*|pruef\w*|verifizier\w*|auswert\w*|analysier\w*)\b|"
    r"\b(?:read|reread|reviewed|checked|verified|analysed|analyzed|les(?:e|en|t)|"
    r"gelesen|prüf\w*|pruef\w*|verifizier\w*|auswert\w*|analysier\w*)\b"
    r"[^.!?]{0,100}\b(?:interview|transcript|transkript|source|evidence|quelle|evidenz)\w*\b|"
    r"\b(?:auf\s+(?:der\s+)?basis\s+(?:des|der|von)|basierend\s+auf|gestützt\s+auf|"
    r"gestuetzt\s+auf|based\s+on|using)\b[^.!?]{0,100}"
    r"\b(?:interview|transcript|transkript|source|evidence|quelle|evidenz)\w*\b",
    re.IGNORECASE,
)


def _clarify_pending_writer_review(
    reply: str,
    *,
    response_language: str,
    has_edits: bool,
) -> str:
    """Make the approval boundary explicit in every reply carrying source edits."""

    if not has_edits:
        claims_applied = bool(
            _WRITER_APPLIED_CLAIM.search(reply)
            and re.search(
                r"\b(?:I|we|ich|wir)\s+(?:(?:have|has|habe|haben)\s+)?"
                r"(?:(?:already|bereits)\s+)?"
                r"(?:applied|saved|published|rewrote|rewritten|revised|edited|updated|"
                r"changed|inserted|replaced|geändert|geaendert|überarbeitet|ueberarbeitet|"
                r"ersetzt|gespeichert|angewendet)\b",
                reply,
                re.IGNORECASE,
            )
        )
        if claims_applied or re.search(
            r"\b(?:ready\s+for\s+review|awaits?\s+(?:your\s+)?confirmation|"
            r"waiting\s+for\s+(?:your\s+)?approval|compiled\s+successfully|"
            r"wartet\s+auf\s+(?:deine|Ihre)\s+Bestätigung|erfolgreich\s+kompiliert)\b",
            reply,
            re.IGNORECASE,
        ):
            return (
                "Es liegt kein geprüfter Änderungsvorschlag zur Bestätigung vor. "
                "Das Manuskript wurde nicht verändert."
                if response_language.lower().startswith("de")
                else "No validated edit proposal is available for approval. "
                "The manuscript was not changed."
            )
        return reply
    german = response_language.lower().startswith("de")
    clarification = (
        "Der Änderungsvorschlag wurde noch nicht angewendet und wartet auf deine Bestätigung."
        if german
        else "The proposed change has not been applied and is waiting for your approval."
    )
    if _WRITER_APPLIED_CLAIM.search(reply):
        reply = (
            "Die angeforderte Neufassung ist als Änderungsvorschlag vorbereitet."
            if german
            else "The requested revision is prepared as a proposal."
        )
    if clarification.casefold() in reply.casefold():
        return reply
    return f"{reply.rstrip()} {clarification}".strip()


def _project_only_reply(value: str, *, response_language: str) -> str:
    """Remove claims of fresh evidence work from a manuscript-only rewrite."""

    if not _WRITER_EVIDENCE_VERIFICATION_CLAIM.search(value):
        return value
    if response_language.lower().startswith("de"):
        return "Die Neufassung der vorhandenen Manuskriptpassage ist vorbereitet."
    return "The revision of the existing manuscript passage is prepared."


def _writer_public_update(
    value: str,
    *,
    response_language: str,
    project_only: bool = False,
) -> str:
    """Prevent progress copy from presenting an unapproved proposal as applied."""

    if project_only and _WRITER_EVIDENCE_VERIFICATION_CLAIM.search(value):
        if response_language.lower().startswith("de"):
            return "Die Neufassung der Manuskriptpassage wird zur Prüfung vorbereitet."
        return "The manuscript passage revision is being prepared for review."
    if not _WRITER_APPLIED_CLAIM.search(value):
        return value
    if response_language.lower().startswith("de"):
        return "Der Änderungsvorschlag wird für deine Prüfung vorbereitet."
    return "The proposed change is being prepared for your review."
