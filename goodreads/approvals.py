"""Changes shown to the user as a preview, waiting for their answer.

Also what Claude is told about previews, so it knows ahead of time whether a change
will be saved straight away or shown to the user first.
"""

# These show a preview first even when the user has turned asking off.
ALWAYS_PREVIEWED = [
    "going back to an earlier page in a book",
    "replacing a review that's already there",
    "moving a book off the Read shelf",
    "deleting any of a book's reading dates",
    "rereading a book on the Read shelf, which asks whether to keep its old dates",
]


def asking_rules(ask):
    """What Claude is told when a chat starts, given the user's ask setting."""
    if ask:
        setting = (
            "The user has asking before changes turned ON, so every change shows "
            "them a preview first and is saved only once they agree."
        )
    else:
        setting = (
            "The user has asking before changes turned OFF, so most changes are "
            "saved straight away, with no preview. These still show a preview "
            "first: " + "; ".join(ALWAYS_PREVIEWED) + "."
        )
    return (
        f"{setting} Removing a book follows its own rule, described in "
        "remove_from_shelves. A result that starts with NOT SAVED YET is a preview, "
        "and one that starts with Saved means the change was made."
    )


def preview_rules(ask):
    """The paragraph every tool that makes changes ends its description with."""
    return f"""
    {asking_rules(ask)}

    After a preview, show the user all of it, and only once they agree, call again
    with the same values and confirmed=true. Never set confirmed without the user's
    answer to that preview. After Saved, tell the user what was changed. If the
    result is unclear, do not call again: tell the user to check Goodreads.
    """


def add_preview_rules(ask):
    """Decorator: end a tool's description with preview_rules(ask)."""
    def add(tool):
        tool.__doc__ = tool.__doc__.rstrip() + "\n" + preview_rules(ask)
        return tool
    return add


def saved_note(confirmed):
    """Said after Saved when no preview was shown, so it doesn't come as a surprise."""
    if confirmed:
        return ""
    return (
        " This was saved straight away, without a preview, because the user turned "
        "off asking before changes."
    )


class Approvals:
    """Each change is a tuple saying exactly what would change.

    A tool first shows the user a preview and remembers the change. The change goes
    ahead only when the tool is called again with confirmed=True and the very same
    change, so Claude can't approve something the user wasn't shown.
    """

    def __init__(self):
        self.waiting = set()

    def remember(self, change):
        self.waiting.add(change)

    def is_approved(self, change, confirmed):
        return bool(confirmed) and change in self.waiting

    def needs_preview(self, change, confirmed, ask):
        """Whether to show change to the user first. If so, it's remembered.

        ask is whether this change needs asking about at all, such as when the user
        hasn't turned asking off, or when the change can't be undone.
        """
        if ask and not self.is_approved(change, confirmed):
            self.remember(change)
            return True
        return False

    def done(self, change):
        self.waiting.discard(change)
