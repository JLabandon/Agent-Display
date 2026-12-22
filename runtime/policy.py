"""Protocol 5 session policy. The order is shared with AgentDisplayFacts.Kind."""
from dataclasses import dataclass
import hashlib
import json

KINDS = ("BLOCKED", "LOST", "MOVED", "ADDED", "MESSAGE", "NONE")
MODES = ("ignore", "defer", "immediate")
PRESETS = ("legacy", "selective", "pull-only")
SELECTIVE = ("immediate", "immediate", "immediate", "defer", "defer", "ignore")


@dataclass(frozen=True)
class Policy:
    name: str = "legacy"
    overrides: tuple = ()
    capacity: int = 16

    def __post_init__(self):
        if self.name not in PRESETS or type(self.capacity) is not int or not 1 <= self.capacity <= 32:
            raise ValueError("Unknown policy or invalid capacity")
        seen = set()
        for rule in self.overrides:
            key, _, mode = rule.partition("=")
            if (self.name != "selective" or key not in KINDS or mode not in MODES
                    or key in seen or key == "NONE"):
                raise ValueError("Expected a unique selective fact override, e.g. ADDED=immediate")
            seen.add(key)

    @property
    def table(self):
        base = SELECTIVE if self.name == "selective" else ("ignore",) * len(KINDS)
        return {**dict(zip(KINDS, base)), **dict(s.split("=") for s in self.overrides)}

    @property
    def wire(self):
        return str(int(self.name != "selective")) + "".join(str(MODES.index(m)) for m in self.table.values())

    def describe(self):
        config = dict(policy=self.name, rules=self.wire, mapping=self.table, capacity=self.capacity,
                      rawChanges=self.name != "selective", pushAllowed=self.name != "pull-only")
        encoded = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
        return dict(config, sha256=hashlib.sha256(encoded).hexdigest())


def options(parser):
    parser.add_argument("--policy", choices=PRESETS, default=Policy().name)
    parser.add_argument("--rule", action="append", default=[], metavar="FACT=MODE")
    parser.add_argument("--capacity", type=int, default=Policy().capacity)


def selected(args):
    return Policy(args.policy, tuple(args.rule), args.capacity)
