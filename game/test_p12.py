"""Headless checks of P12's first zone, B: the cliff path (floor 4) and the crumbling ways (floor 5).
The chasm and the bridge the tablet raises, cracked floor that gives way under a load, thieves who
snatch the load and run to their den, the bandit chief whose charge breaks the floor under him,
purses, Brenn on floor 5, the rope up the cliff, and the King's hall moved to floor 6.

Run: python test_p12.py   (exits non-zero on failure)
"""

import json
import math

import pyxel

import devtools
import lang
import save
from camp import CampScreen
from enemies import Chief, Thief
from objects import Item, cell_center
from palette import PALETTE
from sound import NullSfx
from tables import TUNE
from textures import make_atlas
from things import Thing
from world import BOSS_SLOT, World

lang.current[0] = "en"
W, H = 320, 240
pyxel.init(W, H)
pyxel.colors[:] = PALETTE
atlas = make_atlas()
world = World(atlas, W, H, NullSfx(), start="camp")
p = world.player
party = world.party
camp = CampScreen()


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def tick(n=1):
    for _ in range(n):
        world.update(W // 2, H // 2, False)


def place(cell, yaw=0.0):
    p.x, p.z = cell_center(cell)
    p.yaw = yaw
    world.arrived_on = cell


def said(words):
    return any(words in t for t, _ in world.messages.visible())


def go(name):
    devtools.warp(world, name)
    world.travel = None
    tick(2)


def settle():
    """Wait out a change of floor."""
    for _ in range(200):
        tick()
        if world.travel is None:
            break


# 1. the floors in order: the catacombs, the cliffs (4), the crumbling ways (5), the King's hall (6)
f = world.get_floor
check(f("floor3").d.below == "floor4" and f("floor4").d.below == "floor5" and f("floor5").d.below == "floor6",
      "3 -> the cliffs (4) -> the crumbling ways (5) -> 6")
check(f("floor6").d.above == "floor5" and f("floor6").d.boss is None and any(f("floor6").d.cells_of("H")),
      "the King's hall is floor 6 now")
check(not any(it.kind == "remains_brenn" for it in f("floor2").items)
      and any(it.kind == "remains_brenn" for it in f("floor5").items), "Brenn lies on floor 5 now")

# 2. the chasm: a drop until the tablet is laid in the niche, then a stone bridge
go("floor4")
fl = world.floor
fl.enemies.clear()
span = list(fl.d.cells_of("~"))
check(span and all(fl.d.is_pit(*c) for c in span), "the chasm is a drop")
place((4, 14), 180)
world.arrived_on = None
tick(30)
check(world.floor.name == "floor5", "walking out over it: down to floor 5")
settle()
check(not world.floor.solid(*p.cell) and not world.floor.d.is_hole(*p.cell), "and down on open floor")
go("floor4")
fl = world.floor
fl.enemies.clear()
world.back = Thing("relic_tablet")
niche = fl.fixtures[(0, 11)]
place((1, 11), 270)
world._use_fixture(type("H", (), {"obj": niche})())
check(world.back is None and "relic_tablet" in niche.contents, "the tablet laid in the niche")
check(all(fl.d.char(*c) == "=" for c in span) and said("bridge rises"), "a bridge rises across the chasm")
place((4, 13), 180)
for _ in range(140):
    p.z += 3
    tick()
check(world.floor.name == "floor4" and p.cell[1] >= 17, "walked across the bridge")
tick(5)

# 3. cracked floor holds the party, but gives way under a load
go("floor5")
fl = world.floor
fl.enemies[:] = [e for e in fl.enemies if not isinstance(e, Thief)]
place((8, 10), 180)
for _ in range(40):
    p.z += 3
    tick()
check(world.floor.name == "floor5" and fl.d.char(8, 11) == "%", "with no load, the cracks hold")
world.back = Thing("idol")
place((8, 10), 180)
for _ in range(30):
    p.z += 3
    tick()
    if world.travel is not None:
        break
check(fl.d.char(8, 11) == "O" and said("gives way"), "with a load on the back, the floor gives way")
settle()
check(world.floor.name == "floor6" and world.back is not None and world.back.kind == "idol",
      "the party falls to floor 6, load and all")
check(not world.floor.solid(*p.cell), "down on open floor, not in the rock")
world.back = None

# 4. thieves: they creep up from behind and take the load, or failing that something from a pack
go("floor5")
fl = world.floor
fl.enemies.clear()
thief = Thief(*cell_center((10, 5)), 90)
fl._add_enemy(thief)
check(thief.den == (27, 3), "the thief knows its den")
packs = [list(m.pack) for m in party.members]
for m in party.members:
    m.pack = [None] * len(m.pack)
place((7, 5), 90)
start = abs(thief.x - p.x)
tick(60)
check(abs(thief.x - p.x) > start and thief.load is None, "with nothing to take, it keeps away")
party.mage.give(Thing("bread"))
place((7, 5), 90)  # looking right at it
thief.x, thief.z = cell_center((9, 5))
party.mage.cooldown = 10 ** 6
party.fighter.cooldown = 10 ** 6
for _ in range(120):
    tick()
check(thief.load is None and math.hypot(thief.x - p.x, thief.z - p.z) > 100, "watched, it will not come close")
p.yaw = 270  # Arn turns his back
for _ in range(240):
    tick()
    if thief.load is not None:
        break
check(thief.load is not None and thief.load.kind == "bread" and said("from Mira's pack"),
      "back turned: it slips in and takes something from a pack")
fl.enemies.clear()
for m, pk in zip(party.members, packs):
    m.pack = pk
world.back = Thing("remains_brenn")
party.mage.give(Thing("bread"))
thief = Thief(*cell_center((10, 5)), 90)
fl._add_enemy(thief)
place((5, 5), 270)
thief.x, thief.z = cell_center((7, 5))
for _ in range(240):
    tick()
    if thief.load is not None:
        break
check(world.back is None and thief.load is not None and thief.load.kind == "remains_brenn" and said("snatches"),
      "a load on the back goes first")
for _ in range(1200):
    tick()
    if thief.load is None:
        break
check(thief.load is None and any(it.kind == "remains_brenn" and it.cell in ((27, 3), (26, 3), (27, 2), (27, 4), (26, 2), (26, 4), (28, 3))
                                 for it in fl.items), "and hides it in its den")
world.back = Thing("idol")
place((5, 5), 270)
thief2 = Thief(*cell_center((7, 5)), 90)
fl._add_enemy(thief2)
for _ in range(120):
    tick()
    if thief2.load is not None:
        break
world._damage_enemy(thief2, 99, p.x, p.z)
check(not thief2.alive and any(it.kind == "idol" and abs(it.x - thief2.x) < 5 for it in fl.items) and said("drops"),
      "struck down, a thief drops what it took")
thief3 = Thief(*cell_center((7, 5)), 90)
fl._add_enemy(thief3)
thief3.load = Thing("ring")
world.arrive_surface()
world.report = None
check(thief3.load is None and any(it.kind == "ring" for it in fl.items), "home again: what a thief still held is left in its den")
party.mage.cooldown = 0
party.fighter.cooldown = 0

# 5. the bandit chief: its charge takes it over the cracks, and it falls for good; its key opens the hoard
world.descend()
tick(40)
go("floor5")
fl = world.floor
chief = next(e for e in fl.enemies if isinstance(e, Chief))
fl.enemies[:] = [chief]
check(fl.doors[(24, 11)].lock == "chief_key", "the hoard is locked with the chief's key")
place((24, 13), 180)
chief.x, chief.z = cell_center((24, 17))
chief.yaw = 0.0
chief._set("chase")
chief.charge_timer = 0
for _ in range(200):
    tick()
    if not chief.alive:
        break
check(chief.fell and not chief.alive and said("gives way under the bandit chief"),
      "the chief charges across the cracks and the floor gives way under it")
check(any(it.kind == "chief_key" for it in fl.items) and not fl.solid(*next(it.cell for it in fl.items if it.kind == "chief_key")),
      "its key is left on the edge")
tick(60)
fl.respawn(0, [])
check(BOSS_SLOT in fl.broken and not any(isinstance(e, Chief) for e in fl.enemies), "and it does not come back")
key = next(it for it in fl.items if it.kind == "chief_key")
world._take(key)
door = fl.doors[(24, 11)]
place((24, 12), 0)
hit = type("H", (), dict(kind="door", obj=door, t=50, point=None, cell=(24, 11)))()
world.click(hit)
check(door.lock is None, "the key opens the hoard")

# 6. purses are coins at the camp
for _ in range(2):
    party.fighter.give(Thing("purse"))
coins = world.coins
world.arrive_surface()
check(world.coins == coins + 2 * TUNE["purse_coins"] and any("purses" in line for _, line in world.report),
      "two purses: coins at the camp")
world.report = None

# 7. the rope up the cliff: a shortcut, named as such
world.descend()
tick(40)
go("floor5")
place(next(world.floor.d.cells_of("H")), 0)
world.arrived_on = None
for _ in range(200):
    tick()
    if world.surface:
        break
check(world.surface and "floor5" in world.shortcuts and any("rope up the cliff" in line for _, line in world.report),
      "climbed the rope: the camp can send you down it")
world.report = None
camp.show("down")
check(any("rope down the cliff" in r.label for r in camp.rows(world)), "the camp's way down names the rope")

# 8. saving: the bridge, the floor that gave way; older saves find Brenn where they left her
data = json.loads(json.dumps(save.dump(world)))
other = World(atlas, W, H, NullSfx(), start="camp")
save.restore(other, data)
check(all(other.floors["floor4"].d.char(*c) == "=" for c in span), "the bridge stands after loading")
check(other.floors["floor5"].d.char(8, 11) == "O", "the floor that gave way stays a hole")
old = json.loads(json.dumps(data))
old["floors"] = {"floor2": dict(items=[dict(kind="remains_brenn", charges=0, fuel=0, lost=False, out=False, x=2450, z=950, yaw=0)],
                                doors={}, switches={}, broken=[])}
again = World(atlas, W, H, NullSfx(), start="camp")
save.restore(again, old)
check(any(it.kind == "remains_brenn" for it in again.floors["floor2"].items)
      and not any(it.kind == "remains_brenn" for it in again.get_floor("floor5").items),
      "an older save keeps Brenn where she was, with no second Brenn on floor 5")

# 9. a relic given to Vesk can be borrowed back for the niche; the bridge stays; nothing is settled twice
w9 = World(atlas, W, H, NullSfx(), start="camp")
w9.relic_log.append(("relic_tablet", "restore", "floor1"))
check(w9.lendable() == ["relic_tablet"], "Vesk has the tablet to lend")
w9.talk("scholar")
w9.pages.clear()
c9 = CampScreen()
c9.show("scholar")
row = next(r for r in c9.rows(w9) if "Borrow" in r.label)
row.action(w9)
check(w9.back is not None and w9.back.kind == "relic_tablet" and w9.lent["relic_tablet"] == "out" and not w9.lendable(),
      "borrowed: the tablet on Arn's back")
w9.descend()
for _ in range(40):
    w9.update(W // 2, H // 2, False)
devtools.warp(w9, "floor4")
w9.travel = None
f4 = w9.floor
f4.enemies.clear()
n_log = len(w9.relic_log)
w9.player.x, w9.player.z = cell_center((1, 11))
w9._use_fixture(type("H", (), {"obj": f4.fixtures[(0, 11)]})())
check(len(w9.relic_log) == n_log and w9.lent["relic_tablet"] == "floor4" and all(f4.d.char(*c) == "=" for c in span),
      "laid in the niche: the bridge rises, and the tablet is not settled again")
w9._use_fixture(type("H", (), {"obj": f4.fixtures[(0, 11)]})())
check(w9.back is not None and w9.back.kind == "relic_tablet" and not f4.fixtures[(0, 11)].contents,
      "it can be taken back out of the niche")
data9 = json.loads(json.dumps(save.dump(w9)))
w9b = World(atlas, W, H, NullSfx(), start="camp")
save.restore(w9b, data9)
check(all(w9b.floors["floor4"].d.char(*c) == "=" for c in span) and w9b.lent == {"relic_tablet": "out"},
      "the bridge stands after loading, with the tablet out of its niche")
w9.back = None
w9.party.fighter.give(Thing("relic_tablet"))
from camp import restore
restore(w9, "relic_tablet")
check(len(w9.relic_log) == n_log and w9.lent["relic_tablet"] == "vesk" and w9.lendable() == ["relic_tablet"],
      "given back to Vesk: nothing settled twice, and it can be lent again")

# 10. a spear with a load on the back: Arn punches, and a fist is what is drawn
w9.party.fighter.equip["right"] = Thing("spear")
w9.party.fighter.cooldown = 0
w9.back = Thing("idol")
w9.attack(None)
check(w9.swing_kind == "fist" and any("fist" in t for t, _ in w9.messages.visible()), "a load on the back: a fist")
w9.back = None
w9.party.fighter.cooldown = 0
w9.attack(None)
check(w9.swing_kind == "spear", "no load: the spear")

print("all checks passed")
