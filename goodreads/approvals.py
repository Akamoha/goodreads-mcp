"""Changes shown to the user as a preview, waiting for their answer."""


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
