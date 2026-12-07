"""Delete every container image except the one just deployed.

    python3 scripts/cleanup_images.py <image> <deployed tag>

An image is not always one entry in Artifact Registry. Docker can push it as an
index pointing at further manifests (the image itself, build attestations), and
the registry lists each of those separately. Keeping "the newest entry" therefore
deletes parts of the live image, so what to keep is read from the image instead.

Nothing is deleted unless the deployed image is positively identified.
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

Run = Callable[[list[str]], str]


def run(command: list[str]) -> str:
    """Run a command and return its output. Errors show up in the job's log."""
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout


def deployed_digests(image: str, tag: str, run: Run) -> list[str]:
    """The deployed image's own digest, then those of any manifests it points at."""
    output = run(
        ["docker", "buildx", "imagetools", "inspect", f"{image}:{tag}"]
        + ["--format", "{{json .Manifest}}"]
    )
    manifest = json.loads(output)
    digests = [manifest["digest"], *(m["digest"] for m in manifest.get("manifests") or [])]
    if not all(isinstance(d, str) and _DIGEST.fullmatch(d) for d in digests):
        raise ValueError(f"unexpected digests for {image}:{tag}: {digests}")
    return digests


def clean_up(image: str, tag: str, run: Run = run) -> list[str]:
    """Delete everything but the deployed image. Returns what could not be deleted."""
    keep = deployed_digests(image, tag, run)
    listed = run(
        ["gcloud", "artifacts", "docker", "images", "list", image, "--format=get(DIGEST)"]
    ).split()
    if keep[0] not in listed:
        raise ValueError(f"{image}:{tag} is {keep[0]}, which is not among {listed}")

    print(f"Keeping {image}:{tag}: {', '.join(keep)}")
    remaining = [d for d in dict.fromkeys(listed) if d not in keep]
    # A manifest cannot go before the index that points at it, and the listing
    # does not say which is which, so go round again for as long as that helps.
    while remaining:
        failed = []
        for digest in remaining:
            try:
                run(
                    ["gcloud", "artifacts", "docker", "images", "delete", f"{image}@{digest}"]
                    + ["--quiet", "--delete-tags"]
                )
            except subprocess.CalledProcessError:
                failed.append(digest)
        if len(failed) == len(remaining):
            return failed
        remaining = failed
    return []


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    if left := clean_up(sys.argv[1], sys.argv[2]):
        sys.exit(f"Could not delete: {', '.join(left)}")
