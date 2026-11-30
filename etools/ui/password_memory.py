"""Optional "remember password" for a login form.

The checkbox state is an ordinary preference. The password itself goes to
``etools.core.secret_store`` and only while the box is ticked; unticking forgets it.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QCheckBox, QLineEdit

from etools.core.secret_store import delete_secret, get_secret, set_secret
from etools.i18n import tr


class PasswordMemory:
    def __init__(
        self,
        check: QCheckBox,
        password: QLineEdit,
        key: Callable[[], str],
        *,
        watch: tuple[QLineEdit, ...] = (),
    ) -> None:
        """*key* returns the identity of the login the form currently describes."""
        self.check = check
        self.password = password
        self._key = key
        check.setToolTip(tr("pass.remember_tip"))
        check.toggled.connect(self._on_toggled)
        # A different host / user means a different stored password.
        for edit in watch:
            edit.editingFinished.connect(self.refill)

    def restore(self) -> None:
        """Fill the password field from the store when the box is ticked."""
        if self.check.isChecked():
            self.password.setText(get_secret(self._key()))

    def refill(self) -> None:
        if self.check.isChecked() and not self.password.text():
            self.password.setText(get_secret(self._key()))

    def remember_now(self) -> None:
        """Store (box ticked) or forget (box clear) the typed password; call when connecting."""
        key = self._key()
        if self.check.isChecked() and self.password.text():
            set_secret(key, self.password.text())
        elif not self.check.isChecked():
            delete_secret(key)

    def _on_toggled(self, checked: bool) -> None:
        if checked:
            if self.password.text():
                set_secret(self._key(), self.password.text())
        else:
            delete_secret(self._key())
