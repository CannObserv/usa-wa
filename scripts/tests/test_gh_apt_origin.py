"""GitHub's apt origin supplies ``gh``, and nothing else (#820).

Ubuntu's ``gh`` is 2.45.0, below the v2.78.0 the vendored shipping skill needs:
``pr-merge.sh`` reads a field it lacks and refuses to merge. The knob follows
``cli.github.com``, so the site is scoped as Tailscale's is
(``test_tailscale_apt_pin``). Same files as CannObserv/address-validator#489.

These tests read the deploy artifacts, not the live host: what the host carries
is verified at install time — ``docs/PATCHING.md``.
"""

from __future__ import annotations

import hashlib

from apt_pins import stanzas
from systemd_units import DEPLOY

PIN = DEPLOY / "apt-preferences.d" / "github-cli.pref"
SOURCE = DEPLOY / "apt-sources.d" / "github-cli.sources"
KEY = DEPLOY / "apt-keyrings" / "githubcli-archive-keyring.asc"
SITE = "cli.github.com"
#: Ubuntu's archive sits at apt's default.
UBUNTU_PRIORITY = 500


def test_only_gh_outranks_ubuntu() -> None:
    """The site's catch-all sits below Ubuntu. Under it alone, Ubuntu's 2.45.0 would win,
    so ``gh`` needs its own pin above."""
    pins = stanzas(PIN)
    assert {s["Pin"] for s in pins} == {f"origin {SITE}"}
    priorities = {s["Package"]: int(s["Pin-Priority"]) for s in pins}
    assert set(priorities) == {"*", "gh"}
    assert priorities["*"] < UBUNTU_PRIORITY < priorities["gh"]


def test_the_source_is_githubs_and_signed_by_the_tracked_key() -> None:
    """``Signed-By`` trusts the key for this origin alone, at the path the install uses."""
    assert stanzas(SOURCE) == [
        {
            "Types": "deb",
            "URIs": f"https://{SITE}/packages",
            "Suites": "stable",
            "Components": "main",
            "Architectures": "amd64",
            "Signed-By": f"/etc/apt/keyrings/{KEY.name}",
        }
    ]


def test_the_key_is_the_published_one() -> None:
    """The checksum cli/cli's ``docs/install_linux.md`` lists. The file holds an expired
    key beside the live one, as published. When GitHub publishes a new file, check its
    fingerprints on that page before changing this."""
    assert hashlib.sha256(KEY.read_bytes()).hexdigest() == (
        "cec6e9ed82d3949ca5f4428cc968b41ef5e7416cb3653cdfc2a421977663bbfd"
    )


def test_apt_reads_the_files() -> None:
    """apt ignores other extensions in both directories, and reads an ASCII-armored
    key only from a ``.asc``."""
    assert (PIN.suffix, SOURCE.suffix, KEY.suffix) == (".pref", ".sources", ".asc")
