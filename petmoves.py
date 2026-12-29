"""The pets and their moves, drawn once for every screen: gv draws them itself, the hub hands them to the app and other displays.
A move is the same everywhere because it only depends on which pet it is and how long ago the move began. Standard library only."""
import random

PETS = {
    "cat": {"idle": [" /\\_/\\ ", "( -.- )", ' (")(")'], "working": [" /\\_/\\ ", "( o.o )", " o[==] o", "  o[==]o"],
            "blocked": [" /\\_/\\   |>", "( O.O )  |", ' (")(") /'], "cheer": [" /\\_/\\ ", "( ^o^ )", '\\(")(")/'],
            "yawn": [" /\\_/\\ ", "( -o- ) ~", ' (")(")']},
    "dog": {"idle": ["  ___  ", "U(-.-)U", "  (  ) "], "working": ["  ___  ", "U(o.o)U", " o[==] o", "  o[==]o"],
            "blocked": ["  ___   |>", "U(O.O)U |", "  (  ) /"], "cheer": [" \\___/ ", "U(^o^)U", "  (  ) "],
            "yawn": ["  ___  ", "U(-o-)U ~", "  (  ) "]},
    "owl": {"idle": ["  ,_,  ", " {-,-} ", ' -"-"- '], "working": ["  ,_,  ", " {o,o} ", " o[==] o", "  o[==]o"],
            "blocked": ["  ,_,   |>", " {O,O}  |", ' -"-"- /'], "cheer": [" \\,_,/ ", " {^,^} ", ' -"-"- '],
            "yawn": ["  ,_,  ", " {-o-} ~", ' -"-"- ']},
    "robot": {"idle": ["  _|_  ", " [-_-] ", " /| |\\ "], "working": ["  _|_  ", " [o_o] ", " o[==] o", "  o[==]o"],
              "blocked": ["  _|_   |>", " [O_O]  |", " /| |\\ /"], "cheer": ["  _|_  ", "\\[^_^]/", "  | |  "],
              "yawn": ["  _|_  ", " [-o-] ~", " /| |\\ "]},
    "ghost": {"idle": ["  .-.  ", " (-.-) ", " '~~~' "], "working": ["  .-.  ", " (o.o) ", " o[==] o", "  o[==]o"],
              "blocked": ["  .-.   |>", " (O.O)  |", " '~~~' /"], "cheer": ["  .-.  ", "\\(^o^)/", " '~~~' "],
              "yawn": ["  .-.  ", " (-o-) ~", " '~~~' "]},
    "frog": {"idle": ["  @..@  ", " (----) ", "( >__< )"], "working": ["  @..@  ", " (----) ", " o[==] o", "  o[==]o"],
             "blocked": ["  O..O   |>", " (----)  |", "( >__< ) /"], "cheer": [" \\@..@/ ", " (----) ", "( >__< )"],
             "yawn": ["  -..-  ", " (-oo-) ~", "( >__< )"]},
}
PETS.update({   # earned by levelling up (PET_UNLOCKS)
    "fox": {"idle": [" /\\ /\\ ", "( -.- )", "  >^< ~"], "working": [" /\\ /\\ ", "( o.o )", " o[==] o", "  o[==]o"],
            "blocked": [" /\\ /\\   |>", "( O.O )  |", "  >^< ~ /"], "cheer": [" /\\ /\\ ", "( ^o^ )", "\\ >^< /~"],
            "yawn": [" /\\ /\\ ", "( -o- ) ~", "  >^< ~"]},
    "axolotl": {"idle": ["≈(\\_/)≈", " (-.-) ", " (\")(\") "], "working": ["≈(\\_/)≈", " (o.o) ", " o[==] o", "  o[==]o"],
                "blocked": ["≈(\\_/)≈  |>", " (O.O)   |", ' (")(")  /'], "cheer": ["≈(\\_/)≈", "\\(^o^)/", ' (")(") '],
                "yawn": ["≈(\\_/)≈", " (-o-) ~", ' (")(") ']},
    "dragon": {"idle": [" <\\_/>~", " (-.-)>", " /|  |\\"], "working": [" <\\_/>~", " (o.o)>", " o[==] o", "  o[==]o"],
               "blocked": [" <\\_/>~  |>", " (O.O)>  |", " /|  |\\ /"], "cheer": [" <\\_/>~*", "\\(^o^)>", "  |  | "],
               "yawn": [" <\\_/>~", " (-o-)> ~", " /|  |\\"]},
})
PET_NAMES = list(PETS)
PET_UNLOCKS = {"fox": 5, "axolotl": 10, "dragon": 20}          # level that unlocks them; every other pet is there from the start
HATS = [(3, "party hat", "▲"), (7, "top hat", "▄█▄"), (12, "crown", "♛"), (20, "halo", "◯"), (30, "star crown", "✦♛✦")]


def with_hat(lines, hat):
    """The hat drawn above the pet's head, the same place gv puts it."""
    if not hat:
        return list(lines)
    head = lines[0]
    mid = (len(head) - len(head.lstrip())) + len(head.strip()) // 2
    return [" " * max(0, mid - len(hat[1]) // 2) + hat[1]] + list(lines)


# ---------- moves ----------
FPS = 6
ROWS, SIDE = 6, 4                   # every frame has this many rows (three of pet, one of hat, two of air), and this much room to the right
MOVES = {                           # id: (seconds, what it says)
    "dance": (8, "Got the music in me"), "disco": (8, "Saturday night"), "moonwalk": (8, "Hee-hee!"), "spin": (5, "Wheee!"),
    "flip": (5, "Ta-da!"), "juggle": (8, "Don't talk to me now"), "magic": (6, "Now you see me"), "party": (8, "Party time!"),
    "love": (6, "You're the best"), "wave": (4, "Hi there!"), "sneeze": (4, "Bless me"), "look": (5, "What was that?"),
}
PARTY = ("dance", "disco", "moonwalk", "flip", "party")     # for something good: a commit, a new level
ALONE = ("look", "wave", "sneeze", "spin", "juggle", "moonwalk")     # what it gets up to by itself
EVERY, NOT_BEFORE = 240, 60         # by itself: once in so many seconds, and never in the first part of that time

_FLIP = str.maketrans({"/": "\\", "\\": "/", "^": "v", "v": "^", '"': ",", ",": '"', "'": ".", ".": "'", "_": "¯", "<": "<", ">": ">"})


def _eyes(lines, eye):
    """The pet with other eyes (one character, used for both)."""
    out = list(lines)
    if "@" in out[0]:                                       # the frog's sit on top of its head
        out[0] = out[0].replace("@", eye)
        return out
    face = out[1]
    i, j = face.find("-"), face.rfind("-")
    if 0 <= i < j:
        out[1] = face[:i] + eye + face[i + 1:j] + eye + face[j + 1:]
    return out


def _inside(face):
    """Where the inside of the face begins and ends, between its brackets."""
    i = min((face.find(c) for c in "({[" if c in face), default=0)
    j = max((face.rfind(c) for c in ")}]" if c in face), default=len(face) - 1)
    return i + 1, j


def _turned(lines, k):
    """The head turned k characters to the right; all the way round it shows its back."""
    out = list(lines)
    for row in (0, 1) if "@" in out[0] else (1,):
        line = out[row]
        i, j = (line.find("@"), line.rfind("@") + 1) if row == 0 else _inside(line)
        w = j - i
        strip = line[i:j] + " " * w
        out[row] = line[:i] + "".join(strip[(c - k) % (2 * w)] for c in range(w)) + line[j:]
    return out


def _legs(line, step):
    """Its feet, one step to the side or back."""
    return " " + line if step % 2 else line


def _canvas(width):
    return [[" "] * width for _ in range(ROWS)]


def _put(grid, row, col, text):
    """Text into the picture; spaces leave what is there, and what falls outside is dropped."""
    for i, c in enumerate(text):
        if c != " " and 0 <= row < ROWS and 0 <= col + i < len(grid[0]):
            grid[row][col + i] = c


def move(pet, name, t, hat=None):
    """The pet `t` seconds into a move: ROWS lines of one width, its feet on the last one. It stands where it always stands, at the
    left; what flies around it stays within SIDE characters to its right."""
    base = [l for l in PETS.get(pet, PETS["cat"])["idle"]]
    wide = max(len(l) for l in base)
    b = max(0, int(t * FPS))                                # frames since it began
    grid = _canvas(wide + SIDE)
    right = wide + 1                                        # the free columns at its right
    lines, x, up, wear, over = _eyes(base, "^"), 0, 0, True, []

    if name == "dance":
        beat = b // 2
        x = (0, 1, 2, 1)[beat % 4]
        lines[2] = _legs(lines[2], beat)
        if beat % 4 == 3:                                   # paws in the air
            lines = list(PETS[pet if pet in PETS else "cat"]["cheer"])
        up = 1 if beat % 8 == 7 else 0
        over = [((beat + 2) % 3, right + 1 + beat % 2, "♪"), ((beat + 1) % 4, right - 1 + (beat // 2) % 2, "♫")]
    elif name == "disco":
        lines = _eyes(base, "■")
        beat = b // 3
        x = beat % 2
        lights = ".:*:"
        over = [(0, c, lights[(c + b) % 4]) for c in range(b % 3, wide + SIDE, 3)]
        over += [(1, c, lights[(c - b) % 4]) for c in range((b + 1) % 4, wide + SIDE, 4)]
        over += [(2, wide + 2, "/")] if beat % 2 else [(4, wide + 2, "\\")]
    elif name == "moonwalk":
        lines = _eyes(base, "■")
        round_ = b % 32
        x = 0 if round_ < 4 else min(4, (round_ - 4) // 3) if round_ < 18 else max(0, 4 - (round_ - 18) // 3)
        lines[2] = _legs(lines[2], b // 2)
        if x:
            over = [(5, x - 2 if round_ < 18 else x + wide, "~" if b % 2 else "-")]
    elif name == "spin":
        i, j = _inside(base[1])
        w = 2 * (j - i)
        lines = _turned(_eyes(base, "o"), b % w) if t < 4 else _eyes(base, "x" if b % 4 < 2 else "+")
        over = [(5, right, "~" if b % 2 else "-")] if t < 4 else [(2, right - 1 + b % 3, "*"), (3, right + 1 - b % 3, "·")]
    elif name == "flip":
        k = b % 15
        up = (0, 0, 1, 2, 2, 2, 1, 0)[k] if k < 8 else 0
        if 3 <= k <= 5:                                     # upside down, its hat under it
            lines = [l.translate(_FLIP) for l in reversed(lines)]
            wear, over = False, [(5, wide // 2, hat[1])] if hat else []
        elif k >= 8:
            lines = list(PETS[pet if pet in PETS else "cat"]["cheer"])
            over = [(2, right + (k % 2), "*"), (3, right + 1 - (k % 2), "·")]
    elif name == "juggle":
        lines = _eyes(base, "o")
        path = [(3, 0), (1, 0), (0, 2), (0, 4), (0, 6), (1, 8), (3, 8)]         # up from one paw, over its head, down to the other
        path = [(r, c * (wide + 1) // 8) for r, c in path]
        over = [(*path[(b + n) % 9], "●") for n in (0, 3, 6) if (b + n) % 9 < len(path)]
        lines = _turned(lines, 0)
        lines[2] = _legs(lines[2], b // 4)
    elif name == "magic":
        k = b % 36
        if k < 8:
            lines = _eyes(base, "o")
            over = [(3 - k // 3, right + 1, "*"), (4, right, "/")]
        elif k < 12 or 22 <= k < 25:                        # a puff of smoke
            lines, wear = ["", "", ""], False
            size = k - 8 if k < 12 else 24 - k
            puffs = ("*", "* *", "' * '", "·  '  ·")
            over = [(r, max(0, (wide - len(puff)) // 2), puff) for r, puff in ((3, puffs[max(0, size - 1)]), (4, puffs[size]), (5, puffs[max(0, size - 1)]))]
        elif k < 22:                                        # gone, but for its hat
            lines, wear = ["", "", ""], False
            over = [(5, wide // 2 - len(hat[1]) // 2, hat[1])] if hat else [(5, wide // 2, "?" if k % 6 < 3 else " ")]
        else:
            lines = list(PETS[pet if pet in PETS else "cat"]["cheer"])
            over = [(2, right + k % 2, "*"), (3, right + 1, "·")]
    elif name == "party":
        lines = list(PETS[pet if pet in PETS else "cat"]["cheer"]) if b // 3 % 2 else lines
        up = 1 if b % 6 in (1, 2, 3) else 0
        rng = random.Random(7)
        for _ in range(9):                                  # confetti: each piece keeps its column and falls at its own speed
            col, start, slow, what = rng.randrange(wide + SIDE), rng.randrange(12), rng.choice((1, 2)), rng.choice("*·o'+")
            over.append(((b // slow + start) % 8 - 1, col, what))
    elif name == "love":
        for n, col in enumerate((right, right + 2, right + 1)):
            row = 4 - (b // 2 + n * 2) % 6
            over.append((row, col + (b // 4 + n) % 2 - 1, "♥"))
        x = b // 6 % 2
    elif name == "wave":
        over = [(3, wide, ("/", "|", "\\", "|")[b // 2 % 4])]
        if t > 0.6:
            over += [(2, right - 1, "hi!")]
    elif name == "sneeze":
        if t < 1.0:
            lines, over = _eyes(base, "-"), [(3, wide, " a..")]
        elif t < 1.8:
            lines, over = _eyes(base, "o"), [(3, wide, " aa.")]
            up = 0
        elif t < 2.6:
            lines = _eyes(base, ">")
            x, over = 1, [(4, wide + 1, "~*·" if b % 2 else "·~*"), (2, right - 1, "CHOO")]
        else:
            lines = _eyes(base, "o" if b % 6 else "-")
    elif name == "look":
        side = (0, 1, 1, 0, -1, -1, 0, 0)[int(t * 1.6) % 8]
        lines = _turned(_eyes(base, "-" if b % 11 == 0 else "o"), side)
        over = [(2, right, "?")] if t > 3.4 else []

    if wear and hat:
        lines = with_hat(lines, hat)
    for row, col, text in over:                             # behind the pet
        _put(grid, row, col, text)
    top = ROWS - len(lines) - up
    for n, line in enumerate(lines):
        if line.strip():                                    # the pet hides what is behind it, also inside its face
            lead = len(line) - len(line.lstrip())
            for i, c in enumerate(line.strip()):
                if 0 <= top + n < ROWS and x + lead + i < len(grid[0]):
                    grid[top + n][x + lead + i] = c
    return ["".join(row) for row in grid]


def hat_named(name):
    return next(((n, a) for _, n, a in HATS if n == name), None)


def frames(pet, name, hat=None):
    """A whole move, ready drawn."""
    return [move(pet, name, (i + 0.5) / FPS, hat) for i in range(round(MOVES[name][0] * FPS))]


def alone(now, ahead=0):
    """What an idle pet does by itself at this moment, or begins within `ahead` seconds: (move, when it begins), or None. It follows from
    the clock, so it is the same whenever it is asked."""
    slot = int(now // EVERY)
    rng = random.Random(slot)
    name, start = rng.choice(ALONE), slot * EVERY + rng.randrange(NOT_BEFORE, EVERY - 10)
    return (name, start) if start - ahead <= now < start + MOVES[name][0] else None


def why_line(mood, blocked=0, working=0):
    """One sentence saying why the pet feels as it does right now. The same words on every screen."""
    blocked, working = max(0, int(blocked or 0)), max(0, int(working or 0))
    if mood == "blocked":
        return f"{blocked} agent{'s' if blocked != 1 else ''} waiting on your answer" if blocked else "something needs your answer"
    if mood == "working":
        return f"{working} agent{'s' if working != 1 else ''} working right now" if working else "an agent is working"
    if mood in ("cheer", "dance"):
        return "something good just happened"
    if mood == "hide":
        return "a test failed on a screen"
    if mood == "sleep":
        return "all quiet for over an hour"
    if mood == "yawn":
        return "it is late on your clock"
    return "nothing is waiting and nothing is working"
