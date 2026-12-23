"""recon: a double-entry payment reconciliation engine.

Standard library only. All monetary values are integer minor units.
"""


class InputError(Exception):
    """A hard input or configuration error (maps to exit code 2)."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message
