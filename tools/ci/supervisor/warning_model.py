"""Offline model only. No OS sampler or approved build exists."""
from hashlib import sha256
import json

PHASES = ("preflight", "capture", "post-drain", "pre-relaunch", "post-recovery")
REVIEW = None


def digest(data):
    return sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class Observation:
    def __init__(self, identity, scope, unit):
        manifest, pin, self.sample = REVIEW
        if digest(canonical(manifest)) != pin:
            raise ValueError
        self.identity = identity
        self.manifest = manifest
        self.message = manifest["template"].format(unit=unit)
        self.function = manifest["function"]
        self.binding = dict(manifest=pin, variant=manifest["variant"], scope=scope,
                            source=manifest["source"], samples=[])
        self.observe("preflight")

    def validate_snapshot(self, snapshot):
        if type(snapshot) is not dict or snapshot.keys() != {"identity", "version", "ticks", "maps"}:
            raise ValueError
        identity = snapshot["identity"]
        if type(identity) is not tuple or not all(type(x) is str for x in identity) or identity != self.identity:
            raise ValueError
        if type(snapshot["version"]) is not str or snapshot["version"] != self.manifest["version"]:
            raise ValueError
        if type(snapshot["ticks"]) is not int or snapshot["ticks"] <= 0:
            raise ValueError
        maps = snapshot["maps"]
        if type(maps) is not dict or maps.keys() != self.manifest["objects"].keys():
            raise ValueError
        for entries in maps.values():
            if type(entries) is not list or len(entries) != 1 or type(entries[0]) is not tuple:
                raise ValueError
            dev, ino, mode = entries[0]
            if type(dev) is not int or type(ino) is not int or type(mode) is not str:
                raise ValueError
            if dev < 0 or ino <= 0 or mode != "executable":
                raise ValueError

    def observe(self, phase):
        # Each fixture brackets reads of the opened files with two snapshots.
        samples = self.binding["samples"]
        if phase != PHASES[len(samples)]:
            raise ValueError
        before, opened, after = self.sample(phase)
        self.validate_snapshot(before)
        self.validate_snapshot(after)
        if before != after or type(opened) is not dict or opened.keys() != before["maps"].keys():
            raise ValueError
        objects = {}
        for name, entry in opened.items():
            if type(entry) is not tuple:
                raise ValueError
            device, inode, data = entry
            if type(device) is not int or type(inode) is not int or type(data) is not bytes:
                raise ValueError
            if before["maps"][name] != [(device, inode, "executable")]:
                raise ValueError
            objects[name] = digest(data)
        if objects != self.manifest["objects"]:
            raise ValueError
        # Include mappings in the comparison even for a byte-identical replacement.
        anchor = digest(canonical(before))
        if samples and samples[0]["anchor"] != anchor:
            raise ValueError
        samples.append(dict(phase=phase, anchor=anchor, objects=objects))
