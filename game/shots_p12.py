"""Views of P12's zone B for visual checks: the cliff path between the drops, the chasm before and after
the bridge, a thief (and one running off with a load), cracked floor, the bandit chief, and the maps.

Usage: python shots_p12.py OUT_DIR
"""

import os
import sys

import pyxel

import devtools
import main
from enemies import Chief, Thief
from objects import cell_center
from things import Thing

OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)


def go(name, cell, yaw, pitch=0.0):
    def setup(app):
        w = app.world
        w.report = None
        if w.surface:
            w.descend()
        devtools.warp(w, name)
        w.travel = None
        p = w.player
        p.x, p.z = cell_center(cell)
        p.yaw, p.pitch = yaw, pitch
        w.arrived_on = p.cell
        w.party.mage.cooldown = 10 ** 6
        for e in w.floor.enemies:
            e.update = lambda floor, world, e=e: e.node.refresh()
    return setup


def put(kind, cell, yaw=0.0, load=None):
    def setup(app):
        fl = app.world.floor
        e = next((e for e in fl.enemies if isinstance(e, kind)), None)
        if e is None:
            e = kind(0, 0)
            fl._add_enemy(e)
            e.update = lambda floor, world, e=e: e.node.refresh()
        e.x, e.z = cell_center(cell)
        e.yaw = yaw
        e.load = Thing(load) if load else getattr(e, "load", None)
        e.node.refresh()
        fl.view.move(e.node, e.cell)
    return setup


def bridge(app):
    app.world.floor.raise_bridge()


def charge(app):
    c = next(e for e in app.world.floor.enemies if isinstance(e, Chief))
    c._set("charge")
    c.t = 60
    c.walk_amount = 1.0
    c.node.refresh()


def punch(at):
    def setup(app):
        app.world.swing = at
        app.world.swing_kind = "fist"
    return setup


def both(*fs):
    def setup(app):
        for f in fs:
            f(app)
    return setup


def show_map(name):
    def setup(app):
        w = app.world
        for x in range(w.floor.d.w):
            for y in range(w.floor.d.h):
                w.explored.setdefault(name, set()).add((x, y))
        app.show_map = True
    return setup


SCENES = [
    ("cliff_path", go("floor4", (5, 4), 90), 3),
    ("cliff_down", go("floor4", (22, 5), 180, -25), 3),
    ("chasm", go("floor4", (4, 12), 180, -15), 3),
    ("bridge", both(go("floor4", (4, 12), 180, -15), bridge), 3),
    ("thief", both(go("floor4", (8, 4), 90), put(Thief, (11, 4), 270)), 3),
    ("thief_load", both(go("floor4", (8, 4), 90), put(Thief, (11, 4), 90, "remains_brenn")), 3),
    ("cracks", go("floor5", (8, 9), 180, -20), 3),
    ("chief", both(go("floor5", (21, 17), 90), put(Chief, (23, 17), 270)), 3),
    ("chief_up", both(go("floor5", (21, 17), 90, 25), put(Chief, (23, 17), 270)), 3),
    ("chief_charge", both(go("floor5", (21, 13), 90), put(Chief, (24, 13), 270), charge), 3),
    ("fist", both(go("floor4", (5, 4), 90), punch(9)), 3),
    ("fist_out", both(go("floor4", (5, 4), 90), punch(7)), 3),
    ("map4", both(go("floor4", (2, 2), 90), show_map("floor4")), 3),
    ("map5", both(go("floor5", (8, 18), 0), show_map("floor5")), 3),
]


class ShotApp(main.App):
    START = "camp"
    SAVE = False  # never touch the player's saved game

    def __init__(self):
        self.scene = 0
        self.wait = None
        super().__init__()

    def pointer(self):
        return 300, 20, False

    def update(self):
        if self.wait is None:
            self.help.open = False
            self.show_map = False
            name, setup, frames = SCENES[self.scene]
            setup(self)
            self.wait = frames
        if not self.help.open:
            super().update()
        self.world.messages.lines.clear()

    def draw(self):
        super().draw()
        self.wait -= 1
        if self.wait == 0:
            pyxel.screen.save(os.path.join(OUT, SCENES[self.scene][0] + ".png"), 2)
            self.scene += 1
            self.wait = None
            if self.scene == len(SCENES):
                pyxel.quit()


ShotApp()
