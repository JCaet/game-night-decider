"""Image cleanup after a deploy: it must never delete any part of the live image."""

import json
import subprocess
from itertools import permutations

import pytest
from cleanup_images import clean_up

IMAGE = "registry.example/app"


def _digest(name: str) -> str:
    return "sha256:" + name.encode().hex().ljust(64, "0")


LIVE, LIVE_AMD64, LIVE_PROVENANCE = map(_digest, ("live", "live-amd64", "live-prov"))
OLD, OLD_AMD64, OLDER = map(_digest, ("old", "old-amd64", "older"))


class Registry:
    """Stands in for docker and gcloud, with Artifact Registry's rule about parents."""

    def __init__(self, listed, live_children=(), parents=None, undeletable=(), manifest=None):
        self.listed = list(listed)
        self.parents = dict(parents or {})
        self.parents |= dict.fromkeys(live_children, LIVE)
        self.undeletable = undeletable
        self.manifest = manifest or {"digest": LIVE}
        if live_children:
            self.manifest["manifests"] = [{"digest": d} for d in live_children]
        self.deleted: list[str] = []

    def __call__(self, command):
        if command[0] == "docker":
            assert f"{IMAGE}:v2" in command
            return json.dumps(self.manifest)
        if "list" in command:
            return "\n".join(self.listed) + "\n"
        digest = next(a for a in command if "@" in a).split("@")[1]
        if self.parents.get(digest) in self.listed or digest in self.undeletable:
            raise subprocess.CalledProcessError(1, command)
        self.listed.remove(digest)
        self.deleted.append(digest)
        return ""


def test_keeps_the_whole_live_image_whatever_the_order():
    # A loop rather than parametrize: 720 cases, each of which would set up a database.
    for order in permutations([LIVE, LIVE_AMD64, LIVE_PROVENANCE, OLD, OLD_AMD64, OLDER]):
        registry = Registry(order, [LIVE_AMD64, LIVE_PROVENANCE], parents={OLD_AMD64: OLD})

        assert clean_up(IMAGE, "v2", registry) == [], order

        assert set(registry.listed) == {LIVE, LIVE_AMD64, LIVE_PROVENANCE}, order


def test_live_parts_are_not_even_attempted():
    """The registry refusing is what saved v2.1.2; that must not be relied on."""
    registry = Registry([LIVE_AMD64, LIVE, OLD], [LIVE_AMD64])
    registry.parents.clear()

    clean_up(IMAGE, "v2", registry)

    assert registry.deleted == [OLD]


def test_image_without_an_index():
    registry = Registry([OLD, LIVE, OLDER])

    assert clean_up(IMAGE, "v2", registry) == []
    assert registry.listed == [LIVE]


def test_nothing_to_delete():
    registry = Registry([LIVE])

    assert clean_up(IMAGE, "v2", registry) == []
    assert registry.deleted == []


def test_one_stuck_image_does_not_stop_the_rest():
    registry = Registry([LIVE, OLD, OLDER], undeletable=[OLD])

    assert clean_up(IMAGE, "v2", registry) == [OLD]
    assert registry.deleted == [OLDER]


@pytest.mark.parametrize(
    "manifest",
    [{"digest": None}, {"digest": ""}, {"nope": 1}, {"digest": LIVE, "manifests": [{}]}],
)
def test_deletes_nothing_if_the_live_image_cannot_be_identified(manifest):
    registry = Registry([LIVE, OLD], manifest=manifest)

    with pytest.raises((KeyError, ValueError)):
        clean_up(IMAGE, "v2", registry)
    assert registry.deleted == []


def test_deletes_nothing_if_the_live_image_is_not_listed():
    registry = Registry([OLD, OLDER])

    with pytest.raises(ValueError, match="not among"):
        clean_up(IMAGE, "v2", registry)
    assert registry.deleted == []
