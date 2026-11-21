"""Keys shared by every screen."""

import pyxel


def tab_step():
    """Tab: 1 (the next), Shift+Tab: -1 (the one before), else 0."""
    if not pyxel.btnp(pyxel.KEY_TAB):
        return 0
    return -1 if pyxel.btn(pyxel.KEY_SHIFT) else 1
