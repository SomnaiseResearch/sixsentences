"""The mail layout of the sample extension: the community texts in the sample's frame."""

from sixsentences_server.extension_api import MailLayout

KICKERS = {
    "password_reset": "Account",
    "signup_verification": "Welcome",
    "voice_session": "Studies",
}


def mail_layout(layout: MailLayout) -> str:
    """Frame the community texts with the sample's header and footer."""
    kicker = KICKERS.get(layout.kind, "Sample")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"></head>\n'
        '<body style="font-family:Georgia,serif;background:#fbf8f1;padding:24px">\n'
        f"<header><strong>SAMPLE</strong> / {kicker}</header>\n"
        f"<h1>{layout.title}</h1>\n<p>{layout.intro}</p>\n"
        f'<p><a href="{layout.action_url}">{layout.action_label}</a></p>\n'
        "<footer>Sent by the sample extension.</footer>\n</body></html>"
    )
