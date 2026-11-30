"""Floors, the player's hand, combat, picking, and floor-to-floor travel."""

import math
import os
import random

import pyxel
from pyxel.cube import Vec3

from dungeon import CELL, SIDES, WALL_H, Dungeon
from enemies import Chief, Guardian, Lord, Moth, Skeleton, Thief, line_of_sight
from objects import (DOOR_LIFT, ITEM_RADIUS, Carving, Coffin, Door, Fountain, Item, Niche, Plate, RopeNode, Sconce, Shelf,
                     StairsNode, Switch, cell_center, cell_of, facing_yaw, open_sides)
from camp import GATE_FLOOR, cash_purses, deliver, keep_found, locate, store_materials
from party import SWORD_REACH, Party
from player import RADIUS as PLAYER_RADIUS
from player import Player, move_circle
import records
import spells
from lang import loc, tr
from tables import HABIT_TOP, RELICS, REQUESTS, TUNE, WEAPONS, note_kind
from textures import tile_image
from things import Thing
from view import MAX_DARK, DungeonView

HERE = os.path.dirname(os.path.abspath(__file__))
REACH = 175.0  # how far the hand reaches from the eye
GRAVITY = 0.35  # units / frame^2 for thrown items
THROW_SPEED = 7.5
FALL_FRAMES = 18  # fade out and in when changing floors
STAIRS_HOLD = 46  # frames of darkness while walking the stairs (the steps keep walking pace)
WIPE_FRAMES = 90  # darkness after the party falls, before trying the floor again
ENEMY_KINDS = {"skeleton": Skeleton, "guardian": Guardian, "moth": Moth, "lord": Lord, "thief": Thief, "chief": Chief}
LORD_SLOT = 99  # the boss's mark in Floor.broken (guardians use their order in the map)
BOSS_SLOT = LORD_SLOT
ENEMY_PICK_RADIUS = 26.0
TARGET_RANGE = 7 * CELL  # Tab reaches enemies this far away
ACTIONS = {"item": "take", "switch": "pull", "door": "open / close", "enemy": "attack", "fountain": "drink",
           "carving": "read", "niche": "look", "sconce": "light", "coffin": "look", "shelf": "read"}
FIXTURES = {"F": Fountain, "K": Carving, "N": Niche, "L": Sconce, "C": Coffin, "B": Shelf}
ENTRANCE = "floor1"  # the floor the camp's stairs lead down to
FIST = dict(kind="fist", reach=SWORD_REACH, cooldown=36, stamina=5, stone=1.0, with_load=0.5, load_speed=1.0,
            tech="sweep", tech_mult=1.0)
STONE_KINDS = {"guardian"}  # enemies a maul breaks twice as hard
SURFACE = "camp"  # where the stairs up from the entrance, and the shafts, come out


class Hit:
    def __init__(self, kind, t, point=None, obj=None, cell=None):
        self.kind = kind  # item, enemy, switch, door, floor, wall, none
        self.t = t
        self.point = point
        self.obj = obj
        self.cell = cell


class Floor:
    def __init__(self, name, atlas, door_image, peaceful=False, restored=0, buried=(), niches=None):
        """restored: how many relics went to the scholar; buried: (relic, floor name) laid in niches."""
        self.name = name
        self.peaceful = peaceful
        self.broken = set()  # guardians (their order in the map) destroyed for good
        self.d = Dungeon.load(os.path.join(HERE, "maps", f"{name}.txt"), name)
        d = self.d
        self.doors = {c: Door(c, d.door_axis(*c), d.locks.get(c), door_image) for c in d.cells_of("D")}
        self.switches = {c: Switch(c, open_sides(d, c)) for c in d.cells_of("S")}
        self.fixtures = {c: FIXTURES[d.char(*c)](c, open_sides(d, c)) for c in d.cells_of("".join(FIXTURES))}
        for c, text in d.texts.items():
            self.fixtures[c].text = text
        for c, text in d.texts_ja.items():
            self.fixtures[c].text_ja = text
        for fx in self.fixtures.values():
            if fx.kind == "niche":
                fx.contents = [kind for kind, where in (buried if niches is None else niches) if where == name]
            if fx.kind == "sconce":
                fx.lit = fx.cell in d.sconces_lit
        self.heat = 0  # frames a torch has burned in the library
        self.broken_floor = set()  # cracked cells that gave way (pits now)
        if d.bridge is not None and any(fx.kind == "niche" and d.bridge in fx.contents for fx in self.fixtures.values()):
            self._span()
        self.plates = {c: Plate(c) for c in d.cells_of("_")}
        for src, tgt, mode in d.links:
            source = self.switches.get(src) or self.plates.get(src)
            door = self.doors.get(tgt)
            if source is None or door is None:
                raise ValueError(f"{name}: bad link {src} -> {tgt}")
            source.targets.append((door, mode))
            if mode != "unlock":  # once unlocked, a door opens and shuts by hand
                door.controlled = True

        self.view = DungeonView(d, atlas, blocks_sight=self.blocks_sight)
        for door in self.doors.values():
            self.view.attach(door.node, door.cell)
        for wall in (*self.switches.values(), *self.fixtures.values()):
            for node, cell in wall.nodes:
                self.view.attach(node, cell)
        for plate in self.plates.values():
            self.view.attach(plate.node, plate.cell)
        for c in d.cells_of("XU"):
            self.view.attach(StairsNode(c, d.char(*c) == "X"), c)
        for c in d.cells_of("H"):
            self.view.attach(RopeNode(c), c)

        rnd = random.Random(hash(name) & 0xFFFF)
        self.events = []  # (sound name, (x, z), volume) raised during update
        self.hits = []  # (enemy, (from x, z), thing) struck by thrown things during update
        self.items = []
        for cell, kind in d.items:
            x, z = cell_center(cell)
            self.add_item(Item(kind, x + rnd.uniform(-20, 20), z + rnd.uniform(-20, 20), yaw=rnd.uniform(0, 360)))
        self.enemies = []
        self.woken = 0  # guardians woken by restored relics
        self.bolts = []
        self._rise(restored, buried)
        self.fields = {}  # cell -> spells.Field (walls of fire, ice, light, life)
        self.effects = []  # short-lived sights such as bursts

    def _add_enemy(self, enemy):
        if hasattr(enemy, "den"):
            enemy.den = self.d.den
        self.enemies.append(enemy)
        self.view.attach(enemy.node, enemy.cell)

    def _rise(self, restored, buried):
        """Set out the floor's enemies: those of its map, the guardians woken by the restored relics
        (bar the ones broken for good), less the risen dead that the buried relics laid to rest."""
        for e in self.enemies:
            self.view.detach(e.node)
        self.enemies = []
        self.woken = 0
        if self.peaceful:
            return
        for cell, kind, yaw in self.d.enemies:
            self._add_enemy(ENEMY_KINDS[kind](*cell_center(cell), yaw))
        for _ in range(restored):
            self.wake_guardian()
        for _ in buried:
            self.crumble_one(at_once=True)
        if self.d.boss is not None and LORD_SLOT not in self.broken:
            cell, kind, yaw = self.d.boss
            lord = ENEMY_KINDS[kind](*cell_center(cell), yaw)
            lord.slot = LORD_SLOT
            lord.floor = self
            lord.sconces = sorted((fx for fx in self.fixtures.values() if fx.kind == "sconce"
                                   and math.dist(fx.cell, cell) <= 6), key=lambda fx: fx.cell)
            self._add_enemy(lord)
        for fx in self.fixtures.values():
            if fx.kind == "coffin":  # a new delve: the coffins are shut again
                fx.open = False

    def respawn(self, restored, buried):
        """A new delve: the dead rise again, but a broken guardian stays broken."""
        self.stash_loads()
        self.broken |= {e.slot for e in self.enemies if not e.alive and getattr(e, "slot", None) is not None}
        self._rise(restored, buried)

    def stash_loads(self):
        """What thieves still hold is left in their den (before the floor is saved or set out again)."""
        for e in self.enemies:
            if getattr(e, "load", None) is not None:
                cell = self.landing(e.den or e.cell)
                self.add_item(Item(e.load, *cell_center(cell)))
                e.load = None

    def wake_guardian(self):
        """A restored relic wakes the next stone guardian on this floor, if any are left."""
        if self.woken >= len(self.d.guardians):
            return None
        slot = self.woken
        self.woken += 1
        if slot in self.broken:
            return None
        cell, yaw = self.d.guardians[slot]
        guardian = Guardian(*cell_center(cell), yaw)
        guardian.slot = slot
        self._add_enemy(guardian)
        return guardian

    def crumble_one(self, at_once=False):
        """A buried relic: one of the risen dead on this floor falls apart for good."""
        for e in self.enemies:
            if e.alive and getattr(e, "UNDEAD", False):
                e.hp = 0
                e._set("dead" if at_once else "dying")
                e.node.refresh()
                return e
        return None

    def add_field(self, field):
        old = self.fields.pop(field.cell, None)
        if old is not None:
            self.view.detach(old.node)
        self.fields[field.cell] = field
        self.view.attach(field.node, field.cell)

    def add_effect(self, effect):
        self.effects.append(effect)
        self.view.attach(effect.node, effect.cell)

    def update_spells(self, world):
        for cell, field in list(self.fields.items()):
            if not field.update(world, self):
                del self.fields[cell]
                self.view.detach(field.node)
        for fx in list(self.effects):
            if not fx.update():
                self.effects.remove(fx)
                self.view.detach(fx.node)

    def add_bolt(self, bolt):
        self.bolts.append(bolt)
        self.view.attach(bolt.node, bolt.cell)

    # ------------------------------------------------------------ queries
    def solid(self, gx, gy):
        if self.d.is_wall(gx, gy):
            return True
        door = self.doors.get((gx, gy))
        if door is not None and door.blocks_move:
            return True
        field = self.fields.get((gx, gy))
        return field is not None and field.blocks_all

    def enemy_solid(self, gx, gy):
        """Enemies also keep out of pits, stairwells and warding spells."""
        field = self.fields.get((gx, gy))
        return (self.solid(gx, gy) or self.d.char(gx, gy) in "OXUH~%"
                or (field is not None and field.blocks_enemies))

    def lit_sconces(self):
        return [fx for fx in self.fixtures.values() if fx.kind == "sconce" and fx.lit]

    def sconce_point(self, sc):
        """Where a sconce's flame is, on the face of its wall towards the open cell."""
        x, z = cell_center(sc.cell)
        _, side = sc.nodes[0]
        return x + (side[0] - sc.cell[0]) * CELL * 0.4, z + (side[1] - sc.cell[1]) * CELL * 0.4

    def near_flame(self, cell, reach):
        """Whether a burning sconce is within reach (cells) of this cell."""
        return any(math.dist(sc.cell, cell) <= reach for sc in self.lit_sconces())

    @property
    def sealed(self):
        """The seal laid in this floor's niche: the coffins here sleep for good."""
        return any(fx.kind == "niche" and "relic_seal" in fx.contents for fx in self.fixtures.values())

    def break_floor(self, cell):
        """Cracked floor gives way for good: a pit from now on."""
        self.broken_floor.add(cell)
        self.d.set(*cell, "O")
        self.view.rebuild(cell)

    def _span(self):
        for cell in list(self.d.cells_of("~")):
            self.d.set(*cell, "=")
            if hasattr(self, "view"):
                self.view.rebuild(cell)

    def raise_bridge(self):
        """The relic laid in the niche: a stone bridge rises over the chasm. Returns True if it did."""
        if not any(self.d.cells_of("~")):
            return False
        self._span()
        return True

    def landing(self, cell):
        """Where something falling into this cell from above comes down: the cell, or the nearest open one."""
        if not self.solid(*cell) and not self.d.is_hole(*cell):
            return cell
        open_ = [c for c in self.d.open_cells() if not self.solid(*c) and not self.d.is_hole(*c)]
        return min(open_, key=lambda c: math.dist(c, cell)) if open_ else cell

    def blocks_sight(self, gx, gy):
        door = self.doors.get((gx, gy))
        return door is not None and door.blocks_sight

    def add_item(self, item):
        self.items.append(item)
        item.node.refresh()
        self.view.attach(item.node, item.cell)

    def remove_item(self, item):
        self.items.remove(item)
        self.view.detach(item.node)

    # ------------------------------------------------------------ update
    def update(self, player_cell, messages):
        resting = {it.cell for it in self.items if not it.moving}
        for plate in self.plates.values():
            pressed = plate.cell == player_cell or plate.cell in resting
            if plate.set_pressed(pressed):
                self.emit("plate_down" if pressed else "plate_up", cell_center(plate.cell))
                if pressed:
                    messages.add(tr("Click."))
        standing = {e.cell for e in self.enemies if e.alive}
        for door in self.doors.values():
            sound = door.update(door.cell == player_cell or door.cell in resting or door.cell in standing)
            if sound:
                self.emit(sound, cell_center(door.cell))
        fallen = []
        for it in list(self.items):
            if it.moving and self._step_item(it):
                fallen.append(it)
        return fallen

    def emit(self, name, pos, volume=1.0):
        self.events.append((name, pos, volume))

    def _step_item(self, it):
        """Advance a thrown item. Returns True when it drops to the floor below."""
        it.vy -= GRAVITY
        steps = max(1, int(math.ceil(max(abs(it.vx), abs(it.vz)) / 10)))
        knock = 0.0
        for _ in range(steps):
            nx = it.x + it.vx / steps
            if self.solid(*cell_of(nx, it.z)):
                knock = max(knock, abs(it.vx))
                it.vx *= -0.4
            else:
                it.x = nx
            nz = it.z + it.vz / steps
            if self.solid(*cell_of(it.x, nz)):
                knock = max(knock, abs(it.vz))
                it.vz *= -0.4
            else:
                it.z = nz
        if knock > 1.0:
            self.emit("knock", (it.x, it.z), min(1.0, knock / 6))
        if math.hypot(it.vx, it.vz) > 2.0:
            for e in self.enemies:
                if e.alive and math.hypot(it.x - e.x, it.z - e.z) < e.RADIUS + 6 and it.y < 80:
                    self.hits.append((e, (it.x - it.vx, it.z - it.vz), it.thing))
                    it.vx, it.vz = -it.vx * 0.25, -it.vz * 0.25
                    break
        it.y += it.vy
        if it.y > WALL_H - 12:
            it.y, it.vy = WALL_H - 12, -abs(it.vy) * 0.5
        hole = self.d.is_hole(*it.cell)
        if hole:
            if it.y < -WALL_H * 0.6:
                return True
        elif it.y <= 0:
            if it.vy < -1.5:
                self.emit("thud", (it.x, it.z), min(1.0, -it.vy / 7))
            it.y = 0.0
            it.vy = -it.vy * 0.3
            it.vx *= 0.6
            it.vz *= 0.6
            it.yaw += it.vx * 3
            if abs(it.vy) < 1.0 and math.hypot(it.vx, it.vz) < 0.5:
                it.vx = it.vy = it.vz = 0.0
                it.moving = False
        it.node.refresh()
        self.view.move(it.node, it.cell)
        return False


class Messages:
    LIFETIME = 240

    def __init__(self):
        self.lines = []

    def add(self, text):
        self.lines.append((text, pyxel.frame_count))
        self.lines = self.lines[-3:]

    def visible(self):
        now = pyxel.frame_count
        return [(t, now - f) for t, f in self.lines if now - f < self.LIFETIME]


class World:
    def __init__(self, atlas, w, h, sfx, peaceful=False, start="floor1"):
        """start: a floor's name, or "camp" to begin at the camp (the surface menu)."""
        self.had = set()  # one-of-a-kind things (request items, relics) a restored save already had somewhere
        self.lent = {}  # relic kind -> where a settled relic is now: "out" (carried off), "vesk", or the floor of its niche
        self.bridged = set()  # floors whose chasm a stone bridge spans
        self.sfx = sfx
        self.peaceful = peaceful  # no enemies (for puzzle tests)
        self.party = Party()
        self.atlas = atlas
        self.door_image = tile_image(atlas, "door")
        self.w, self.h = w, h
        self.floors = {}
        self.journal = []  # every entry read so far (see records.py), to read again (J)
        self.relic_log = []  # (relic kind, 'restore' or 'bury', floor name) in the order they were settled
        self.surface = start == SURFACE  # at the camp: the app shows the camp's menu instead of the dungeon
        self.floor = self.get_floor(ENTRANCE if self.surface else start)
        self.player = Player(self.floor.d.start, self.floor.solid)
        self.hand = None  # the Thing held in the cursor, or None
        self.back = None  # a heavy Thing Arn carries on his back, or None
        self.coins = TUNE["coins_start"]
        self.quests = {}  # request id -> 'accepted' or 'done'
        self.screen = None  # 'scholar' when a camp screen should open
        self.armory = ["spear"]  # weapons kept at the camp, to choose from before a delve (Arn holds the sword)
        self.store = {}  # materials kept at the camp for the smith: kind -> how many
        self.techniques = set()  # heavy blows learned by bringing their books back ('heavy')
        self.shortcuts = []  # floors whose shaft up to the camp has been climbed: the camp can send you down it
        self.report = None  # [(kind, line)] of what the last delve brought back, shown on reaching the camp
        self.delve = dict(log=0, coins=self.coins, opened=None)  # how things stood when this delve began
        self.want_save = False  # set when the game should be saved (on leaving and on reaching the camp)
        self.pages = []  # (title, text) to read, picked up by the app
        self.heard = {}  # person -> how many entries of relic_log they have spoken about
        self.seen = set()  # relics whose lore has been read
        self.ending = None
        self.messages = Messages()
        self.explored = {}  # floor name -> set of cells
        self.arrived_on = None  # stairs cell we arrived on; ignored until we step off
        self.travel = None  # [frame, target floor, message, how]
        self.hover = None
        self.shake = 0.0  # screen shake strength, decays every frame
        self.no_harm = False  # development switch: the party takes no blows
        self.hitstop = 0  # frames the action stands still after a blow (hit stop)
        self.held = [False, False, False]  # click, Space, Tab pressed during a hit stop
        self.flash = 0  # frames of the light/dark flash when an enemy is destroyed or a member falls
        self.last_step = 0
        self.rnd = random.Random()
        self.swing = 0  # frames left of the sword-swing overlay
        self.swing_kind = "fist"  # what the overlay shows: the weapon's kind, or "fist"
        self.heavy = 0  # frames left of a heavy blow's overlay
        self.ticks = 0  # frames of play in the dungeon
        self.moths_told = False  # the player has been told moths cannot put out a Light ward
        self.popups = []  # [world pos, text, age, color]
        self.wipe = None  # frames since the party fell
        self.hurt_flash = 0
        self.mode = "mouse"  # which device picks the target: the one used last
        self.key_target = None  # Hit chosen with Tab
        self.key_pick = None  # (kind, obj) of that choice, to follow it across frames
        self.player.can_run = lambda: not self.party.fighter.tired and self.back is None
        self.player.speed_scale = lambda: (TUNE["carry_speed"] * self.weapon()["load_speed"]) if self.back is not None else 1.0

    def get_floor(self, name):
        if name not in self.floors:
            fl = self.floors[name] = Floor(name, self.atlas, self.door_image, self.peaceful,
                                           len(self.restored), self.buried, self.in_niches)
            if name in self.bridged:
                fl.raise_bridge()
            for it in list(fl.items):  # a one-of-a-kind thing a saved game already has (it was moved to this floor later)
                if it.kind in self.had:
                    fl.remove_item(it)
        return self.floors[name]

    # ------------------------------------------------------------ the old kingdom
    @property
    def restored(self):
        return [k for k, how, _ in self.relic_log if how == "restore"]

    @property
    def buried(self):
        return [(k, where) for k, how, where in self.relic_log if how == "bury"]

    @property
    def in_niches(self):
        """(relic, floor) for each relic lying in a niche now: the buried ones not taken out again,
        and settled ones carried back down and laid in one."""
        return ([(k, where) for k, where in self.buried if k not in self.lent]
                + [(k, where) for k, where in self.lent.items() if where.startswith("floor")])

    def lend(self, kind):
        """Vesk lends a relic given to him: its power stays at the camp, and it goes on Arn's back."""
        if self.back is not None:
            return False
        self.back = Thing(kind)
        self.lent[kind] = "out"
        self.screen = None
        self.messages.add(tr('Vesk lends you {name}. "Its power stays here. Bring it back when you are done."',
                             name=self.back.name))
        return True

    def read(self, entry):
        """Show an entry (see records.py) to read now, and keep it in the journal."""
        self.pages.append(records.page(entry))
        if entry not in self.journal:
            self.journal.append(entry)

    def settle_relic(self, thing, how):
        """A relic restored (given to the scholar) or buried (laid in a niche): the dungeon changes at once."""
        self.relic_log.append((thing.kind, how, self.floor.name))
        woke = []
        for fl in self.floors.values():
            if self.peaceful:
                continue
            if how == "restore":
                if fl.wake_guardian() is not None:
                    woke.append(tr("floor {n}", n=fl.name[5:]))
            else:
                e = fl.crumble_one()
                if e is not None and fl is self.floor:
                    fl.emit("collapse", (e.x, e.z), 0.7)
        self.messages.add(tr("A relic restored: lamps relight below.") if how == "restore" else tr("A relic laid to rest: the dark deepens below."))
        if woke:
            self.messages.add(tr("A stone guardian wakes on {floors}.", floors=", ".join(woke)))
        self.sfx.play("flash" if how == "restore" else "freeze")
        if len(self.relic_log) == len(RELICS) and self.ending is None:
            self.ending = "restore" if len(self.restored) > len(self.buried) else "bury"
            self.read(("end", self.ending))

    def talk(self, who):
        """What someone at the camp has to say: an introduction, then their word on each relic settled."""
        if who not in self.heard:
            self.read(("talk", who, "intro"))
            self.heard[who] = 0
        new = self.relic_log[self.heard[who]:]
        for kind, how, _ in new:
            self.read(("talk", who, f"{kind}:{how}"))
        self.heard[who] = len(self.relic_log)
        if not new and not self.pages:
            self.read(("talk", who, "intro"))
        if who == "scholar" and (any(self.carried(kind) for kind in RELICS) or self.lendable()):
            self.screen = "scholar"

    def carried(self, kind):
        return locate(self, kind) is not None

    def lendable(self):
        """The relics Vesk has and can lend: given to him, and not out again now."""
        return [k for k in RELICS if (k in self.restored and k not in self.lent) or self.lent.get(k) == "vesk"]

    # ------------------------------------------------------------ the camp and the delve
    def descend(self, name=ENTRANCE):
        """From the camp into the dungeon: down the stairs to the entrance, or down an opened shaft."""
        for fl in self.floors.values():
            fl.respawn(len(self.restored), self.buried)
        self.surface = False
        self.report = None
        self.floor = self.get_floor(name)
        d = self.floor.d
        p = self.player
        p.solid = self.floor.solid
        p.pitch, p.dip, self.shake = 0.0, 0.0, 0.0
        if name != ENTRANCE and d.gate is not None:  # the gravekeeper's gate
            cell, p.yaw = d.gate
        else:
            cell = next(d.cells_of("U" if name == ENTRANCE else "H"))
            for dx, dy in SIDES:  # face the way out of the stairwell
                if not d.is_wall(cell[0] + dx, cell[1] + dy):
                    p.yaw = math.degrees(math.atan2(dx, -dy)) % 360
                    break
        p.x, p.z = cell_center(cell)
        self.arrived_on = cell
        self.delve = dict(log=len(self.relic_log), coins=self.coins, opened=None)
        self.travel = [FALL_FRAMES + 1, name, "", "arrive"]  # fade in from the dark
        self.sfx.play("stairs_down")
        self.messages.lines.clear()
        self._warn_guardians()
        self.want_save = True

    def arrive_surface(self, fallen=False):
        """Back at the camp: hand over what was asked for, rest, and list what this delve brought."""
        report = []
        if fallen:
            report.append(("bad", tr("The party fell on floor {n}. The gravekeeper carried you back.",
                                     n=self.floor.name[5:])))
            lost = [it.thing.name for it in self.floor.items if it.thing.lost]
            if lost:
                report.append(("bad", tr("Left where you fell: {things}. M shows the place.", things=tr(", ").join(lost))))
        for fl in self.floors.values():
            fl.stash_loads()
        for rid in list(self.quests):
            report += deliver(self, rid)
        report += cash_purses(self)
        report += keep_found(self)
        for kind, how, where in self.relic_log[self.delve["log"]:]:
            if how == "bury":
                report.append(("relic", tr("{name}: laid to rest on floor {n}.", name=loc(RELICS[kind], "name"), n=where[5:])))
        for kind in RELICS:
            if self.carried(kind) and kind in self.lent:
                report.append(("relic", tr("{name}: brought back. Give it back to Vesk, or take it down again.",
                                           name=loc(RELICS[kind], "name"))))
            elif self.carried(kind):
                report.append(("relic", tr("{name}: brought back. Give it to Vesk, or take it down to a niche.",
                                           name=loc(RELICS[kind], "name"))))
        report += store_materials(self)
        found = locate(self, "drill_book")
        if found is not None and "heavy" not in self.techniques:
            found[1]()
            self.techniques.add("heavy")
            report.append(("good", tr("Learned from the guards' drill book: the heavy blow (G). It works differently with each weapon.")))
        if self.back is not None and self.back.kind not in RELICS:
            report.append(("good", tr("On Arn's back: {name}", name=self.back.name)))
        if self.delve["opened"]:
            name = self.delve["opened"]
            line = ("The rope up the cliff on floor {n} is fixed: the camp can send you down it." if self.get_floor(name).d.rope
                    else "The shaft from floor {n} is open: the camp can send you down it.")
            report.append(("good", tr(line, n=name[5:])))
        gained = self.coins - self.delve["coins"]
        if gained > 0:
            report.append(("good", tr("Coins earned: {n}", n=gained)))
        if not report:
            report.append(("plain", tr("Nothing brought back this time.")))
        self.party.rest()
        self.surface = True
        self.travel = self.wipe = None
        self.screen = None
        self.messages.lines.clear()
        self.report = report
        self.delve = dict(log=len(self.relic_log), coins=self.coins, opened=None)
        self.want_save = True

    def _warn_guardians(self):
        awake = sum(e.alive and isinstance(e, Guardian) for e in self.floor.enemies)
        if awake:
            self.messages.add(tr("Stone guardians walk this floor ({n}). M shows where.", n=awake))

    # ------------------------------------------------------------ frame
    def update(self, mx, my, clicked, attack_key=False, tab=False, mouse_moved=False):
        """One frame. attack_key: Space (act on the target); tab: 1 picks the next target, -1 the one before."""
        if self.hitstop > 0:  # the action stands still for a moment after a blow; input waits
            self.hitstop -= 1
            self.flash = max(0, self.flash - 1)
            self.held = [h or n for h, n in zip(self.held, (clicked, attack_key, tab))]
            for e in self.floor.enemies:
                if e.jolt > 0:
                    e.jolt -= 1
                    e.node.refresh()
            return
        if any(self.held):
            clicked, attack_key, tab = (h or n for h, n in zip(self.held, (clicked, attack_key, tab)))
            self.held = [False, False, False]
        self.flash = max(0, self.flash - 1)
        self.party.tick()
        self.party.needs(self.messages)
        self.swing = max(0, self.swing - 1)
        self.heavy = max(0, self.heavy - 1)
        self.hurt_flash = max(0, self.hurt_flash - 1)
        if clicked or mouse_moved:
            self.mode = "mouse"
        if self.wipe is not None:
            self._update_wipe()
        elif self.travel is not None:
            self._update_travel()
        else:
            p = self.player
            ox, oz = p.x, p.z
            p.update()
            if p.running and (p.x, p.z) != (ox, oz):
                f = self.party.fighter
                f.stamina = max(0.0, f.stamina - TUNE["stamina_run"] / 60)
            self._keep_apart()
            self._check_cell_events()
            self.hover = self.pick(mx, my)
            if tab:
                self._next_target(tab if self.mode == "keys" else 0)
                self.mode = "keys"
            elif self.mode == "keys":
                self._next_target(False)
            if clicked:
                self.click(self.hover)
            if attack_key:
                self.act()
        p = self.player
        if self.wipe is None:
            self._update_combat()
        for it in self.floor.update(p.cell, self.messages):
            self.floor.remove_item(it)
            below = self.get_floor(self.floor.d.below)
            it.y, it.vy = WALL_H * 0.9, 0.0
            spot = below.landing(it.cell)
            if spot != it.cell:
                it.x, it.z = cell_center(spot)
            below.add_item(it)
        for name, pos, volume in self.floor.events:
            self.sfx.play(name, volume, math.hypot(pos[0] - p.x, pos[1] - p.z))
        self.floor.events.clear()
        self._footsteps()
        self.sfx.ambience()
        self._update_shake()
        yaw, pitch = p.yaw, p.pitch
        if self.shake > 0:
            yaw += self.rnd.uniform(-1, 1) * self.shake * 1.5
            pitch += self.rnd.uniform(-1, 1) * self.shake * 2.5
        light = self.party.light
        view = self.floor.view
        view.lamps = [self.floor.sconce_point(sc) for sc in self.floor.lit_sconces()]
        if self.floor.d.lit:
            view.dark = 0
        else:
            gloom = len(self.buried) - len(self.restored)  # buried relics deepen the dark, restored ones relight old lamps
            view.dark = max(-2, (MAX_DARK if light <= 0 else round((1 - light) * 4)) + gloom)
        view.flicker_amount = 1.0 if light > 0 else 0.2
        view.update(p.eye, yaw, pitch, pyxel.frame_count)
        self.explored.setdefault(self.floor.name, set()).update(self.floor.view.shown)
        for pop in self.popups:
            pop[2] += 1
        self.popups = [pop for pop in self.popups if pop[2] < 45]

    # ------------------------------------------------------------ combat
    # ------------------------------------------------------------ the catacombs
    def in_light(self):
        """The party has a flame: a torch burning, or a burning sconce close by."""
        return self.party.light > 0 or self.floor.near_flame(self.player.cell, TUNE["sconce_reach"] * 0.8)

    def douse_torches(self):
        """Moths smother every torch the party holds."""
        out = False
        for m in self.party.members:
            for slot in ("right", "left"):
                t = m.equip[slot]
                if t is not None and t.is_torch and t.fuel > 0 and not t.out:
                    t.out = out = True
        if out:
            self.sfx.play("fizzle")
            self.messages.add(tr("Moths swarm over the torch and smother it! Light it again at a burning sconce."))

    def _use_sconce(self, sc):
        torches = [t for m in self.party.members for t in (m.equip["right"], m.equip["left"])
                   if t is not None and t.is_torch and t.fuel > 0]
        if sc.lit:
            dark = [t for t in torches if t.out]
            for t in dark:
                t.out = False
            if dark:
                self.sfx.play("cast")
                self.messages.add(tr("You light the torch again from the sconce."))
            else:
                self.messages.add(tr("The sconce burns. The dead near it sleep."))
        elif any(not t.out for t in torches):
            sc.lit = True
            self.sfx.play("cast")
            self.messages.add(tr("You light the sconce."))
        else:
            self.messages.add(tr("No flame to light it with."))

    def _burn_shelf(self, shelf):
        shelf.burnt = True
        self.floor.emit("burn", cell_center(shelf.cell))
        self.messages.add(tr("A shelf catches fire! Its books are lost."))

    def ignite(self, cells):
        """Fire magic reaching these wall cells: cold sconces catch, and dry shelves burn."""
        lit = 0
        for cell in cells:
            fx = self.floor.fixtures.get(cell)
            if fx is None:
                continue
            if fx.kind == "sconce" and not fx.lit:
                fx.lit = True
                lit += 1
            elif fx.kind == "shelf" and not fx.burnt:
                self._burn_shelf(fx)
        if lit:
            self.messages.add(tr("The fire catches in a sconce.") if lit == 1
                              else tr("The fire catches in {n} sconces.", n=lit))
        return lit

    def relight_torches(self):
        """A fire ward lights the party's smothered torches again."""
        dark = [t for m in self.party.members for t in (m.equip["right"], m.equip["left"])
                if t is not None and t.is_torch and t.fuel > 0 and t.out]
        for t in dark:
            t.out = False
        if dark:
            self.messages.add(tr("The fire ward lights the torch again."))
        return len(dark)

    def _update_catacombs(self):
        fl = self.floor
        p = self.player
        self.ticks += 1
        if self.ticks % 10 == 0 and not fl.sealed and not self.in_light():
            for fx in fl.fixtures.values():
                if fx.kind != "coffin" or fx.open:
                    continue
                if math.dist(fx.cell, p.cell) > TUNE["coffin_reach"] or fl.near_flame(fx.cell, TUNE["sconce_reach"]):
                    continue
                fx.open = True
                side = min((c for _, c in fx.nodes), key=lambda c: math.dist(c, p.cell))
                risen = Skeleton(*cell_center(side), facing_yaw(p.x - cell_center(side)[0], p.z - cell_center(side)[1]))
                risen.risen = True
                fl._add_enemy(risen)
                risen._set("chase")
                risen.last_seen = (p.x, p.z)
                fl.emit("collapse", cell_center(side))
                self.messages.add(tr("In the dark, a coffin lid grinds open!"))
                break
        if fl.d.in_library(*p.cell) and self.party.flame > 0:
            fl.heat += 1
            if fl.heat == TUNE["library_warn_sec"] * 60:
                self.messages.add(tr("The dry pages crackle in the torch's heat."))
            if fl.heat >= TUNE["library_burn_sec"] * 60:
                shelves = [fx for fx in fl.fixtures.values() if fx.kind == "shelf" and not fx.burnt]
                if shelves:
                    self._burn_shelf(min(shelves, key=lambda fx: math.dist(fx.cell, p.cell)))
                fl.heat = TUNE["library_warn_sec"] * 60
        else:
            fl.heat = max(0, fl.heat - 2)

    def _update_combat(self):
        fl = self.floor
        self._update_catacombs()
        for e in fl.enemies:
            e.update(fl, self)
            fl.view.move(e.node, e.cell)
        for bolt in list(fl.bolts):
            hit = bolt.step(fl)
            if hit is None:
                fl.view.move(bolt.node, bolt.cell)
                continue
            fl.bolts.remove(bolt)
            fl.view.detach(bolt.node)
            fl.emit("bolt_hit", (bolt.pos.x, bolt.pos.z))
            if hit == "wall":
                if bolt.element == "fire":
                    self.ignite([bolt.cell])
                continue
            fx, fz = bolt.pos.x - bolt.vel.x, bolt.pos.z - bolt.vel.z
            if bolt.element is None:
                self._damage_enemy(hit, bolt.damage, fx, fz, bolt.caster, "wizard")
            else:
                row = spells.SPELLS[(bolt.element, "bolt")]
                spells.strike(self, hit, bolt.caster, bolt.element, row, bolt.power, fx, fz, bolt.damage)
                if bolt.element in spells.SOUND:
                    fl.emit(spells.SOUND[bolt.element], (bolt.pos.x, bolt.pos.z), 0.7)
        f = self.party.fighter
        for e, (fx, fz), thing in fl.hits:
            row = thing.row
            amount = self.rnd.randint(row["throw_min"], row["throw_max"]) + f.bonus("dex", "dex_per_throw", "ninja")
            self.award(f, "ninja", TUNE["xp_throw"])
            self._damage_enemy(e, amount, fx, fz, f, "ninja")
        fl.hits.clear()
        fl.update_spells(self)
        if self.party.alive:
            self.party.companion(self, fl)

    def _keep_apart(self):
        """Bodies do not overlap: push the player out of living enemies."""
        p = self.player
        for e in self.floor.enemies:
            if not e.alive:
                continue
            dx, dz = p.x - e.x, p.z - e.z
            d = math.hypot(dx, dz)
            gap = PLAYER_RADIUS + e.RADIUS
            if 1e-6 < d < gap:
                push = gap - d
                p.x, p.z = move_circle(p.x, p.z, dx / d * push, dz / d * push, PLAYER_RADIUS, self.floor.solid)

    def _enemy_in_front(self):
        p = self.player
        yr = math.radians(p.yaw)
        fx, fz = math.sin(yr), -math.cos(yr)
        best, best_d = None, self.weapon()["reach"]
        for e in self.floor.enemies:
            dx, dz = e.x - p.x, e.z - p.z
            d = math.hypot(dx, dz)
            if e.alive and d < best_d and dx * fx + dz * fz > d * 0.6:
                best, best_d = e, d
        return best

    def weapon(self):
        """How Arn's weapon swings (data/weapons.csv); a fist when the right hand holds none."""
        t = self.party.fighter.equip["right"]
        if t is not None and t.kind in WEAPONS:
            return WEAPONS[t.kind]
        return FIST

    def _blow(self):
        """Damage of one blow with the weapon in hand, before any heavy-blow multiplier."""
        f = self.party.fighter
        w = self.weapon()
        weapon = f.equip["right"]
        if weapon is not None and weapon.row["damage_max"] > 0 and not (self.back is not None and w["with_load"] == 0):
            lo, hi = weapon.row["damage_min"], weapon.row["damage_max"]
        else:
            lo, hi = TUNE["fist_min"], TUNE["fist_max"]
        amount = self.rnd.randint(lo, hi) + f.bonus("str", "str_per_damage", "fighter") + self.party.ward("fire")
        if f.tired or (self.back is not None and w["with_load"] > 0):
            amount = max(1, amount // 2)
        return amount

    def _hit(self, enemy, amount):
        if enemy.KIND in STONE_KINDS:
            amount = round(amount * self.weapon()["stone"])
        p = self.player
        self._damage_enemy(enemy, amount, p.x, p.z, self.party.fighter, "fighter")

    def attack(self, enemy):
        """Swing the weapon in Arn's right hand (or a fist), hitting enemy if it is within reach."""
        f = self.party.fighter
        if not f.up or f.cooldown:
            return
        w = self.weapon()
        f.stamina = max(0.0, f.stamina - w["stamina"])
        f.busy(max(12, w["cooldown"] - (f.level["fighter"] - 1) * TUNE["swing_cooldown_per_level"]))
        self.swing = 12
        self.swing_kind = w["kind"]
        self.sfx.play("swing")
        reach = w["reach"]
        if self.back is not None and w["with_load"] == 0:
            self.messages.add(tr("The spear is no use with a load on the back: Arn hits with his fist."))
            reach = FIST["reach"]
            self.swing_kind = "fist"
        p = self.player
        if enemy is not None and enemy.alive and math.hypot(enemy.x - p.x, enemy.z - p.z) <= reach:
            self._hit(enemy, self._blow())

    def heavy_blow(self):
        """G: the heavy blow learned from the drill book. What it does depends on the weapon."""
        f = self.party.fighter
        if "heavy" not in self.techniques:
            self.messages.add(tr("Arn knows no heavy blow yet."))
            return
        if not f.up or f.cooldown or self.hitstop or self.travel is not None or self.wipe is not None:
            return
        if self.back is not None:
            self.messages.add(tr("Not with a load on the back."))
            return
        if f.stamina < TUNE["tech_stamina"]:
            self.messages.add(tr("Arn is too tired for a heavy blow."))
            return
        w = self.weapon()
        f.stamina -= TUNE["tech_stamina"]
        f.busy(TUNE["tech_cooldown"])
        self.swing = 12
        self.swing_kind = w["kind"]
        self.heavy = 12
        self.sfx.play("swing")
        self.shake = max(self.shake, 0.25)
        p = self.player
        yr = math.radians(p.yaw)
        fx, fz = math.sin(yr), -math.cos(yr)
        mult = w["tech_mult"] if w is not FIST else 1.0
        tech = w["tech"]
        for e in list(self.floor.enemies):
            if not e.alive:
                continue
            dx, dz = e.x - p.x, e.z - p.z
            d = math.hypot(dx, dz)
            ahead = dx * fx + dz * fz
            if tech == "sweep":
                struck = d <= w["reach"] + 20 and ahead > 0
            elif tech == "thrust":
                struck = 0 < ahead <= w["reach"] * 1.6 and abs(dx * fz - dz * fx) < 30 + e.RADIUS
            else:  # quake: the target hard, everyone around shaken
                struck = d <= w["reach"] and ahead > d * 0.5
                if not struck and d <= TUNE["quake_radius"]:
                    e.hurt(1, p.x, p.z)
                    e.cooldown = max(getattr(e, "cooldown", 0), 45)
                    if e.state == "attack":
                        e._set("chase")
                    continue
            if struck:
                self._hit(e, round(self._blow() * mult))

    def _damage_enemy(self, enemy, amount, from_x, from_z, by=None, skill=None):
        guard = getattr(enemy, "guard", None)
        if guard is not None:  # the Lord of the Tombs: only as hurt as its hall is lit
            amount = guard(amount)
            if amount <= 0:
                self.sfx.play("fizzle")
                self.messages.add(tr("The blow passes through the Lord like smoke. Light the sconces of its hall!"))
                return
        killed = enemy.hurt(amount, from_x, from_z)
        stop = min(TUNE["hitstop_max"], TUNE["hitstop_base"] + amount * TUNE["hitstop_per_damage"])
        if killed:
            stop += TUNE["hitstop_kill"]
            self.flash = 6
        self.stop(stop)
        enemy.jolt = max(enemy.jolt, int(stop))
        if by is self.party.fighter:
            self.shake = max(self.shake, 0.08)  # the striker shakes a little, the struck a lot
        self.sfx.play("hit_bone", 1.0, math.hypot(enemy.x - self.player.x, enemy.z - self.player.z))
        self._popup(enemy.center + Vec3(0, 25, 0), str(amount), 1)
        if killed:
            self.messages.add(tr("The {name} falls apart.", name=enemy.called))
            if enemy.KIND == "lord":
                self.messages.add(tr("The Lord of the Tombs falls. The catacombs grow quiet."))
            if getattr(enemy, "load", None) is not None:
                self.messages.add(tr("The thief drops {name}.", name=enemy.load.name))
                self.floor.add_item(Item(enemy.load, enemy.x, enemy.z))
                enemy.load = None
            if enemy.KIND == "chief":
                self.messages.add(tr("The bandit chief falls. His brass key clatters to the floor."))
                self.floor.add_item(Item(Thing("chief_key"), enemy.x, enemy.z))
            if enemy.KIND == "skeleton" and self.rnd.random() < TUNE["bone_drop"]:
                self.floor.add_item(Item(Thing("bone"), enemy.x + self.rnd.uniform(-10, 10), enemy.z + self.rnd.uniform(-10, 10)))
        if by is not None:
            self.award(by, skill, amount * TUNE["xp_hit"] + (TUNE["xp_kill"] if killed else 0))

    def snatchable(self):
        """Whether a thief has something to take: the load on Arn's back, or anything in a pack."""
        return self.back is not None or any(t is not None for m in self.party.members if m.up for t in m.pack)

    def snatch(self, thief):
        """A thief takes the load off Arn's back first; failing that, something from a pack, at random."""
        if self.back is not None:
            thief.load, self.back = self.back, None
            self.messages.add(tr("A thief snatches {name} off Arn's back and runs!", name=thief.load.name))
        else:
            held = [(m, i) for m in self.party.members if m.up for i, t in enumerate(m.pack) if t is not None]
            if not held:
                return
            m, i = self.rnd.choice(held)
            thief.load, m.pack[i] = m.pack[i], None
            self.messages.add(tr("A thief snatches {name} from {member}'s pack and runs!", name=thief.load.name, member=m.called))
        self.sfx.play("lift")
        self.shake = max(self.shake, 0.3)

    def thief_stash(self, thief, floor):
        """The thief reaches its den and drops what it took there."""
        floor.add_item(Item(thief.load, thief.x, thief.z))
        if floor is self.floor:
            self.messages.add(tr("The thief has hidden {name} in its den.", name=thief.load.name))
        thief.load = None

    def chief_falls(self, chief, floor):
        """The chief's charge takes it over cracked floor or the edge: it falls for good, and its key stays behind."""
        cell = chief.cell
        if floor.d.char(*cell) == "%":
            floor.break_floor(cell)
        floor.emit("collapse", (chief.x, chief.z))
        chief.hp = 0
        chief.fell = True
        chief.rush = None
        chief._set("dying")
        dx, dz = (chief.x - self.player.x), (chief.z - self.player.z)
        back = floor.landing(cell_of(chief.x - dx * 0.3, chief.z - dz * 0.3))
        floor.add_item(Item(Thing("chief_key"), *cell_center(back)))
        self.shake = 1.0
        self.messages.add(tr("The floor gives way under the bandit chief! He falls into the dark below."))
        self.messages.add(tr("His brass key is left on the edge."))

    def stop(self, frames):
        self.hitstop = max(self.hitstop, int(frames))

    def award(self, member, skill, xp):
        """Practice in a skill; announce a habit grown (skills grow by use, up to HABIT_TOP)."""
        if xp <= 0:
            return
        for lv in member.gain_xp(skill, xp):
            self.messages.add(tr("{name}'s {skill} habit grows: {lv}/{top}.", name=member.called, lv=lv, skill=tr(skill), top=HABIT_TOP))
            self.sfx.play("levelup")

    def _popup(self, pos, text, kind):
        self.popups.append([pos, text, 0, kind])

    def hit_party(self, amount, enemy):
        """An enemy's blow lands on the front member."""
        m = self.party.front()
        if self.no_harm:  # development switch (F6 in debug mode)
            self.sfx.play("hurt")
            return
        m.damage(max(1, amount - m.defense - self.party.ward("frost")))
        self.sfx.play("hurt")
        self.shake = max(self.shake, 0.35)
        self.hurt_flash = 8
        if not m.up:
            self.messages.add(tr("{name} falls!", name=m.called))
            self.stop(TUNE["hitstop_fall"])
            self.flash = 6
        if not self.party.alive:
            self.wipe = 0
            self.sfx.play("defeat")
            self.messages.add(tr("The party has fallen..."))

    def _update_wipe(self):
        self.wipe += 1
        if self.wipe >= WIPE_FRAMES:
            self._fall_back()

    def _fall_back(self):
        """The party has fallen: what Arn carried stays where he fell; the party wakes at the camp."""
        p = self.player
        for thing in (self.back, self.hand):
            if thing is None:
                continue
            thing.lost = True
            item = Item(thing, p.x + self.rnd.uniform(-15, 15), p.z + self.rnd.uniform(-15, 15), yaw=self.rnd.uniform(0, 360))
            self.floor.add_item(item)
            item.moving = self.floor.d.is_hole(*item.cell)
        self.back = self.hand = None
        self.swing = 0
        self.popups.clear()
        self.arrive_surface(fallen=True)

    def _footsteps(self):
        step = int(self.player.bob / math.pi)
        if step != self.last_step:
            kind = "run" if self.player.running else "step"
            self.sfx.play(f"{kind}{step % 2}", self.rnd.uniform(0.75, 1.0))
            self.last_step = step

    def _update_shake(self):
        p = self.player
        if self.shake > 0.02:
            a = self.shake * 7
            p.shake = (self.rnd.uniform(-a, a), self.rnd.uniform(-a, a) * 0.6, self.rnd.uniform(-a, a))
            self.shake *= 0.9
        else:
            self.shake = 0.0
            p.shake = (0.0, 0.0, 0.0)
        p.dip *= 0.9

    def _check_cell_events(self):
        p = self.player
        cell = p.cell
        if self.arrived_on is not None and cell != self.arrived_on:
            self.arrived_on = None
        ch = self.floor.d.char(*cell)
        cx, cz = cell_center(cell)
        near_center = math.hypot(p.x - cx, p.z - cz)
        if ch == "%" and near_center < 40 and self.back is not None:
            self.floor.break_floor(cell)
            self.floor.emit("collapse", (cx, cz))
            self.messages.add(tr("The cracked floor gives way under {name}!", name=self.back.name))
            self._start_travel(self.floor.d.below, "You fall through a pit!", "fall")
        elif self.floor.d.is_pit(*cell) and near_center < 36:
            self._start_travel(self.floor.d.below, "You fall through a pit!", "fall")
        elif ch == "X" and near_center < 30 and cell != self.arrived_on:
            self._start_travel(self.floor.d.below, "You go down the stairs.", "stairs_down")
        elif ch == "U" and near_center < 30 and cell != self.arrived_on:
            self._start_travel(self.floor.d.above, "You climb the stairs.", "stairs_up")
        elif ch == "H" and near_center < 30 and cell != self.arrived_on:
            self._start_travel(SURFACE, "You climb the old shaft to the camp.", "stairs_up")

    def _start_travel(self, target, message, how):
        if target is None:
            return
        self.travel = [0, target, message, how]
        self.sfx.play(how)

    def _landing(self, cell, ch):
        """Stairs lead to the matching stairs on the next floor (the nearest, if the maps do not line up)."""
        d = self.floor.d
        cells = list(d.cells_of(ch))
        if not cells or cell in cells:
            return cell
        cell = min(cells, key=lambda c: math.dist(c, cell))
        for dx, dy in SIDES:  # face the way out of the stairwell
            if not d.is_wall(cell[0] + dx, cell[1] + dy):
                self.player.yaw = math.degrees(math.atan2(dx, -dy)) % 360
                break
        return cell

    def _travel_hold(self):
        return 0 if self.travel[3] in ("fall", "arrive") else STAIRS_HOLD

    def _update_travel(self):
        self.travel[0] += 1
        frame, target, message, how = self.travel
        if frame == FALL_FRAMES and target == SURFACE:
            here = self.floor
            if here.d.char(*self.player.cell) == "H" and here.name not in self.shortcuts:
                self.shortcuts.append(here.name)
                self.delve["opened"] = here.name
            self.arrive_surface()
        elif frame == FALL_FRAMES:
            self.floor = self.get_floor(target)
            p = self.player
            p.solid = self.floor.solid
            cx, cz = cell_center(p.cell)
            if how == "fall":
                spot = self.floor.landing(p.cell)
                if spot != p.cell:
                    p.x, p.z = cell_center(spot)
                self.sfx.play("land")
                self.shake = 1.0
                p.dip = 30.0  # knocked to the ground, then getting up
            else:
                cell = self._landing(p.cell, "U" if how == "stairs_down" else "X")
                p.x, p.z = cell_center(cell)
                self.arrived_on = cell
            self.messages.add(tr(message))
            self._warn_guardians()
        elif frame >= FALL_FRAMES * 2 + self._travel_hold():
            self.travel = None

    @property
    def fade(self):
        """0 = clear, 1 = black."""
        if self.wipe is not None:
            w = self.wipe
            if w < WIPE_FRAMES:
                return min(1.0, w / 50)
            return 1 - (w - WIPE_FRAMES) / FALL_FRAMES
        if self.travel is None:
            return 0.0
        f = self.travel[0]
        if f <= FALL_FRAMES:
            return f / FALL_FRAMES
        return min(1.0, 2 - (f - self._travel_hold()) / FALL_FRAMES)

    # ------------------------------------------------------------ hand
    def click(self, hit):
        near = hit.t <= REACH
        if self.hand is None:
            if hit.kind == "enemy":
                self.attack(hit.obj)
            elif hit.kind == "item" and near:
                self._take(hit.obj)
            elif hit.kind == "floor" and near and self.back is not None:
                self._set_down(hit.point)
            elif hit.kind in ("carving", "niche", "sconce", "coffin", "shelf") and near:
                self._use_fixture(hit)
            elif hit.kind == "fountain" and near:
                for m in self.party.members:
                    if m.up:
                        m.water = 100.0
                        m.warned.discard("thirsty")
                self.sfx.play("drink")
                self.messages.add(tr("You drink the cold water."))
            elif hit.kind == "switch" and near:
                hit.obj.toggle()
                self.sfx.play("lever")
                self.messages.add(tr("You pull the lever."))
            elif hit.kind == "door" and near:
                self._use_door(hit.obj)
            return
        if hit.kind in ("carving", "niche", "sconce", "coffin", "shelf") and near:
            self._use_fixture(hit)
        elif hit.kind == "fountain" and near and self.hand.kind == "waterskin":
            self.hand.charges = self.hand.row["charges"]
            self.sfx.play("drink")
            self.messages.add(tr("You fill the waterskin."))
        elif hit.kind == "door" and near and hit.obj.lock is not None:
            if hit.obj.lock == self.hand.kind:
                hit.obj.lock = None
                hit.obj.target_open = True
                self.hand = None
                self.sfx.play("unlock")
                self.messages.add(tr("The key turns. The door opens."))
            else:
                self.messages.add(tr("It doesn't fit."))
        elif hit.kind == "floor" and near:
            p = hit.point
            item = Item(self.hand, p.x, p.z, yaw=random.uniform(0, 360))
            self.floor.add_item(item)
            item.moving = self.floor.d.is_hole(*item.cell)  # dropped into a hole: let it fall
            if not item.moving:
                self.sfx.play("thud", 0.35)
            self.messages.add(tr("You put down {name}.", name=item.name))
            self.hand = None
        else:
            self._throw(hit)

    def _take(self, item):
        thing = item.thing
        thing.lost = False
        if thing.row["heavy"]:
            if self.back is not None:
                self.messages.add(tr("You already carry {name}.", name=self.back.name))
                return
            self.floor.remove_item(item)
            self.back = thing
            self.sfx.play("lift")
            self.messages.add(tr("You lift {name} onto your back.", name=thing.name))
            self._lore(thing)
            return
        self.floor.remove_item(item)
        self.sfx.play("pickup")
        self._lore(thing)
        for rid, req in REQUESTS.items():
            if note_kind(rid) == thing.kind:  # a request found in the dungeon
                if rid not in self.quests:
                    self.quests[rid] = "accepted"
                if ("note", rid) not in self.journal:
                    self.journal.append(("note", rid))
                self.messages.add(loc(req, "text"))
                self.messages.add(tr("New request: {title}.", title=loc(req, "title")))
                return
        self.hand = thing
        self.messages.add(tr("You take {name}.", name=thing.name))

    def _lore(self, thing):
        """The first time a relic is picked up, read what it tells of the old kingdom."""
        if thing.kind in RELICS and thing.kind not in self.seen:
            self.seen.add(thing.kind)
            self.read(("relic", thing.kind))

    def _use_fixture(self, hit):
        fx = hit.obj
        if fx.kind == "carving":
            self.read(("carving", self.floor.name, *fx.cell))
        elif fx.kind == "sconce":
            self._use_sconce(fx)
        elif fx.kind == "coffin":
            self.messages.add(tr("An empty coffin.") if fx.open else tr("A sealed coffin. Something lies still inside."))
        elif fx.kind == "shelf":
            if fx.burnt:
                self.messages.add(tr("Only ash is left."))
            elif not self.in_light():
                self.messages.add(tr("Too dark to read."))
            else:
                self.read(("book", self.floor.name, *fx.cell))
        elif fx.kind == "niche":
            relic = self.hand if self.hand is not None and self.hand.kind in RELICS else None
            if relic is None and self.back is not None and self.back.kind in RELICS:
                relic = self.back
            if relic is None:
                if fx.contents and self.back is None:  # take a relic back out
                    kind = fx.contents.pop()
                    self.back = Thing(kind)
                    self.lent[kind] = "out"
                    self.sfx.play("lift")
                    self.messages.add(tr("You take {name} back out of the niche. What was done stays done.", name=self.back.name))
                elif fx.contents:
                    self.messages.add(tr("Set down the load on your back first."))
                else:
                    self.read(("line", "niche"))
                return
            if relic is self.hand:
                self.hand = None
            else:
                self.back = None
            fx.contents.append(relic.kind)
            self.messages.add(tr("You lay {name} in the niche.", name=relic.name))
            if relic.kind in self.lent:  # settled already: laid here, it changes nothing more
                self.lent[relic.kind] = self.floor.name
                self.sfx.play("freeze")
            else:
                self.settle_relic(relic, "bury")
            if relic.kind == self.floor.d.bridge and self.floor.raise_bridge():
                self.bridged.add(self.floor.name)
                self.floor.emit("collapse", cell_center(fx.cell))
                self.shake = 1.0
                self.messages.add(tr("Stone grinds on stone: a bridge rises across the chasm."))

    def _set_down(self, point):
        item = Item(self.back, point.x, point.z, yaw=self.player.yaw + 90)
        self.floor.add_item(item)
        item.moving = self.floor.d.is_hole(*item.cell)
        self.sfx.play("thud", 0.6)
        self.messages.add(tr("You set down {name}.", name=self.back.name))
        self.back = None

    def _use_door(self, door):
        if door.lock is not None:
            self.messages.add(tr("It is locked."))
        elif door.controlled:
            self.messages.add(tr("It won't budge. A lever or a plate must work it."))
        else:
            door.target_open = not door.target_open

    def _throw(self, hit):
        o, d = hit.ray
        start = o + d * 18
        if self.floor.solid(*cell_of(start.x, start.z)):
            start = o
        item = Item(self.hand, start.x, start.z, y=start.y - 7, yaw=self.player.yaw)
        item.vx, item.vy, item.vz = d.x * THROW_SPEED, d.y * THROW_SPEED + 1.5, d.z * THROW_SPEED
        item.moving = True
        self.floor.add_item(item)
        self.sfx.play("throw")
        self.messages.add(tr("You throw {name}.", name=item.name))
        self.hand = None

    # ------------------------------------------------------------ magic
    def cast(self, runes):
        """The leader casts a rune spell (power, element, shape)."""
        if self.wipe is not None or self.travel is not None:
            return "wait"
        return spells.cast(self, self.party.leader, runes)

    def aim(self):
        """Where a spell bolt starts and which way it flies: at the targeted enemy, else straight ahead."""
        o, d = self.screen_ray(self.w // 2, self.h // 2)
        start = o + d * 20 + Vec3(0, -8, 0)
        hit = self.target
        if hit is not None and hit.kind == "enemy" and hit.obj.alive:
            return start, (hit.obj.center - start).normalize()
        return start, d

    # ------------------------------------------------------------ targets
    @property
    def target(self):
        """What Space acts on: the Tab choice, or what the mouse points at."""
        return self.key_target if self.mode == "keys" else self.hover

    def act(self):
        """Space: act on the target; with nothing to act on, swing at whatever is in front."""
        hit = self.target
        idle = (hit is None or hit.kind in ("wall", "none") or (hit.kind == "floor" and self.back is None)
                or (hit.kind != "enemy" and hit.t > REACH))
        if self.hand is None and idle:
            self.attack(self._enemy_in_front())
        elif hit is None:
            self._throw(self._ahead())
        else:
            self.click(hit)

    def action_name(self, hit):
        """A word for what acting on hit would do, or None."""
        if hit is None or self.travel is not None:
            return None
        if hit.kind == "enemy":
            return "attack" if self.hand is None else "throw"
        if hit.t > REACH:
            return None if self.hand is None else "throw"
        if self.hand is None:
            if hit.kind == "door" and (hit.obj.controlled or hit.obj.lock is not None):
                return "try"
            if hit.kind == "door":
                return "close" if hit.obj.target_open else "open"
            if hit.kind == "floor" and self.back is not None:
                return "set down load"
            if hit.kind == "item" and hit.obj.thing.row["heavy"]:
                return "lift"
            if hit.kind == "niche" and self.back is not None and self.back.kind in RELICS:
                return "lay to rest"
            if hit.kind == "sconce" and hit.obj.lit:
                return "light torch" if any(t is not None and t.is_torch and t.out for m in self.party.members
                                            for t in (m.equip["right"], m.equip["left"])) else "look"
            return ACTIONS.get(hit.kind)
        if hit.kind == "floor":
            return "put down"
        if hit.kind == "door" and hit.obj.lock is not None:
            return "use key"
        if hit.kind == "fountain" and self.hand.kind == "waterskin":
            return "fill"
        if hit.kind in ("carving", "sconce", "coffin", "shelf"):
            return ACTIONS[hit.kind]
        if hit.kind == "niche":
            return "lay to rest" if self.hand.kind in RELICS else "look"
        return "throw"

    def _ahead(self):
        """A target-less hit straight ahead (Space with nothing chosen throws this way)."""
        o, d = self.screen_ray(self.w // 2, self.h // 2)
        hit = Hit("none", REACH * 4)
        hit.ray = (o, d)
        return hit

    def key_targets(self):
        """Things Tab can choose, left to right on screen."""
        p = self.player
        fl = self.floor
        eye = p.eye
        out = []

        def add(kind, point, obj, cell, reach):
            v = point - eye
            t = v.length()
            if t > reach or t < 1e-3:
                return
            sp = self.project(point)
            if sp is None or not (0 <= sp[0] < self.w and 0 <= sp[1] < self.h):
                return
            if not line_of_sight(fl.solid, eye.x, eye.z, point.x - v.x / t * 55, point.z - v.z / t * 55):
                return
            hit = Hit(kind, t, point, obj, cell)
            hit.ray = (eye, v * (1 / t))
            hit.screen = sp
            out.append(hit)

        for e in fl.enemies:
            if e.alive:
                add("enemy", e.center, e, e.cell, TARGET_RANGE)
        for it in fl.items:
            if not it.moving:
                add("item", it.center, it, it.cell, REACH)
        for door in fl.doors.values():
            x, z = cell_center(door.cell)
            add("door", Vec3(x, 50, z), door, door.cell, REACH + 15)
        walls = [("switch", sw, 55) for sw in fl.switches.values()]
        walls += [(fx.kind, fx, 22 if fx.kind == "fountain" else 50) for fx in fl.fixtures.values()]
        for kind, wall, y in walls:
            x, z = cell_center(wall.cell)
            for _, side in wall.nodes:
                dx, dz = side[0] - wall.cell[0], side[1] - wall.cell[1]
                if (p.x - x) * dx + (p.z - z) * dz > CELL / 2:  # on this face's side
                    add(kind, Vec3(x + dx * (CELL / 2 + 1), y, z + dz * (CELL / 2 + 1)), wall, wall.cell, REACH + 10)
        if self.hand is not None or self.back is not None:
            yr = math.radians(p.yaw)
            spot = Vec3(p.x + math.sin(yr) * 60, 0, p.z - math.cos(yr) * 60)
            if not fl.solid(*cell_of(spot.x, spot.z)):
                add("floor", spot, None, cell_of(spot.x, spot.z), REACH)
        out.sort(key=lambda h: h.screen[0])
        return out

    def _next_target(self, advance):
        """Follow the chosen target; advance 1 moves to the next one to the right, -1 back to the left."""
        hits = self.key_targets()
        keys = [(h.kind, h.obj) for h in hits]
        if not hits:
            self.key_target = self.key_pick = None
            return
        if self.key_pick in keys:
            i = keys.index(self.key_pick)
            i = (i + advance) % len(hits)
        else:  # nothing chosen yet, or it is gone: the one nearest the middle of the view
            i = min(range(len(hits)), key=lambda k: abs(hits[k].screen[0] - self.w / 2)
                    + abs(hits[k].screen[1] - self.h / 2) * 0.5 + (0 if hits[k].kind == "enemy" else 20))
        self.key_target = hits[i]
        self.key_pick = keys[i]

    # ------------------------------------------------------------ picking
    def screen_ray(self, mx, my):
        """Eye position and unit direction through screen pixel (mx, my)."""
        p = self.player
        cam = self.floor.view.camera
        yr, pr = math.radians(p.yaw), math.radians(p.pitch)
        fwd = Vec3(math.sin(yr) * math.cos(pr), math.sin(pr), -math.cos(yr) * math.cos(pr))
        right = fwd.cross(Vec3.UP).normalize()
        up = right.cross(fwd)
        k = math.tan(math.radians(cam.fov) / 2)
        nx = (2 * (mx + 0.5) / self.w - 1) * k * self.w / self.h
        ny = (1 - 2 * (my + 0.5) / self.h) * k
        return p.eye, (fwd + right * nx + up * ny).normalize()

    def project(self, pt):
        """Screen pixel of a world point (inverse of screen_ray), or None if behind."""
        p = self.player
        cam = self.floor.view.camera
        yr, pr = math.radians(p.yaw), math.radians(p.pitch)
        fwd = Vec3(math.sin(yr) * math.cos(pr), math.sin(pr), -math.cos(yr) * math.cos(pr))
        right = fwd.cross(Vec3.UP).normalize()
        up = right.cross(fwd)
        v = pt - p.eye
        z = v.dot(fwd)
        if z <= 0:
            return None
        k = math.tan(math.radians(cam.fov) / 2)
        nx = v.dot(right) / z / (k * self.w / self.h)
        ny = v.dot(up) / z / k
        return (nx + 1) * self.w / 2 - 0.5, (1 - ny) * self.h / 2 - 0.5

    def pick(self, mx, my):
        o, d = self.screen_ray(mx, my)
        hit = self._pick_grid(o, d, 8 * CELL)
        for it in self.floor.items:
            if it.moving:
                continue
            c = it.center
            oc = o - c
            b = oc.dot(d)
            disc = b * b - (oc.dot(oc) - ITEM_RADIUS * ITEM_RADIUS)
            if disc < 0:
                continue
            t = -b - math.sqrt(disc)
            if 0 < t < hit.t:
                hit = Hit("item", t, o + d * t, it, it.cell)
        for e in self.floor.enemies:
            if not e.alive:
                continue
            for cy in (20, 45, 70):  # three spheres stacked along the body
                oc = o - Vec3(e.x, cy, e.z)
                b = oc.dot(d)
                disc = b * b - (oc.dot(oc) - ENEMY_PICK_RADIUS * ENEMY_PICK_RADIUS)
                if disc < 0:
                    continue
                t = -b - math.sqrt(disc)
                if 0 < t < hit.t:
                    hit = Hit("enemy", t, o + d * t, e, e.cell)
        hit.ray = (o, d)
        return hit

    def _pick_grid(self, o, d, max_t):
        fl = self.floor
        gx, gz = cell_of(o.x, o.z)
        inf = float("inf")
        sx = 1 if d.x > 0 else -1
        sz = 1 if d.z > 0 else -1
        tx = ((gx + (sx > 0)) * CELL - o.x) / d.x if d.x else inf
        tz = ((gz + (sz > 0)) * CELL - o.z) / d.z if d.z else inf
        dtx = CELL / abs(d.x) if d.x else inf
        dtz = CELL / abs(d.z) if d.z else inf
        t0 = 0.0
        while t0 < max_t:
            t1 = min(tx, tz)
            door = fl.doors.get((gx, gz))
            if door is not None:
                cx, cz = cell_center((gx, gz))
                t = ((cz - o.z) / d.z if d.z else inf) if door.axis == "x" else ((cx - o.x) / d.x if d.x else inf)
                if t0 <= t <= t1 and door.open * WALL_H * DOOR_LIFT <= o.y + d.y * t <= WALL_H:
                    return Hit("door", t, o + d * t, door, (gx, gz))
            ch = fl.d.char(gx, gz)
            if d.y < 0:
                t = -o.y / d.y
                if t0 <= t <= t1:
                    return Hit("floor", t, o + d * t, None, (gx, gz))
            if d.y > 0 and ch not in "UH":
                t = (WALL_H - o.y) / d.y
                if t0 <= t <= t1:
                    return Hit("wall", t, o + d * t, None, (gx, gz))
            if tx < tz:
                gx += sx
                t0, tx = tx, tx + dtx
            else:
                gz += sz
                t0, tz = tz, tz + dtz
            if fl.d.is_wall(gx, gz):
                sw = fl.switches.get((gx, gz))
                y = o.y + d.y * t0
                if sw is not None and 25 <= y <= 85:
                    return Hit("switch", t0, o + d * t0, sw, (gx, gz))
                fx = fl.fixtures.get((gx, gz))
                if fx is not None and y <= (65 if fx.kind == "fountain" else 85):
                    return Hit(fx.kind, t0, o + d * t0, fx, (gx, gz))
                return Hit("wall", t0, o + d * t0, None, (gx, gz))
        return Hit("none", max_t)
