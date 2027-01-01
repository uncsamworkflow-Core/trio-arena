"""The roster, in display order."""
from .baselines import BASELINES, DESKS, Hold
from .claude import HOUSE
from .engines import ENGINES
from .proven import TRADERS
from .yours import MINE

ALL = TRADERS + MINE + HOUSE + ENGINES + BASELINES + DESKS


def roster(only=None, holds=()):
    """holds: coins to hold besides Bitcoin, one account each."""
    out = []
    for c in ALL:
        s = c(); out.append(s)
        if c is Hold:
            out += [Hold(x) for x in dict.fromkeys(h.upper().removesuffix("USDT") for h in holds) if x != "BTC"]
    return [s for s in out if only is None or s.id in only]
