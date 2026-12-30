# Patching OS packages (#497)

Split out of [`DEPLOYMENT-HOST.md`](DEPLOYMENT-HOST.md) (#820), which keeps the other host hazards.

This image masks the apt timers, and `APT::Periodic::Enable` is `0`, so nothing patches the host
unattended. Posture `scheduled`: a weekly (monthly until 2026-11-29), owner-approved run under
the vendored `patching-hosts` skill (its `SKILL.md`, "The run"), in the knob's window. What only the
owner knows — the window, quiet ranges, the backup standing in for a dump, the caller — is the knob
[`.skills/patching-hosts`](../.skills/patching-hosts), pinned by
`scripts/tests/test_patching_hosts_knob.py`: move a timer without its quiet range, or add one
that runs a Python module without its `restarter` or `not-restarter:` line, and the suite fails.
Step 0, by hand: #430.

The host files, tracked and tested:

- **needrestart list-only** (`deploy/needrestart.conf.d/usa-wa.conf`,
  `test_needrestart_dropin.py`). Without it apt's `needrestart -m u` hook runs in Ubuntu mode and
  **restarts services by itself**, Postgres and `usa-wa` included. It does not cover
  `postgresql-16`'s own prerm/postinst, which bounce the cluster: the skill holds that package as
  its own step.
- **Tailscale scoped** (`deploy/apt-preferences.d/tailscale.pref`, `test_tailscale_apt_pin.py`):
  the origin is followed in the maintenance lane, so the site sits below Ubuntu and only
  `tailscale` and its keyring above. Tailscale's own auto-update is off on the node and the
  tailnet.
- **`gh` from GitHub** (`test_gh_apt_origin.py`): [below](#github-cli).

```bash
sudo install -m 644 deploy/needrestart.conf.d/usa-wa.conf /etc/needrestart/conf.d/
sudo needrestart -m u -r l -b    # must print "Disabling Ubuntu mode"; restarts nothing
sudo install -m 644 deploy/apt-preferences.d/tailscale.pref /etc/apt/preferences.d/
apt-cache policy tailscale       # candidate at 600; the site's release lines at 100
bash skills/patching-hosts/scripts/read-knob.sh --host "$(hostname)"   # findings: []
```

**After a run that upgrades `systemd`,** which re-executes PID1, read
`systemd-analyze get-log-target` before the reboot and after it:

- **Before:** `journal-or-kmsg` is the pass, as on 2026-12-30, after two re-execs and
  the reloads that followed, with the #520 drop-in in place (CannObserv/provisioner#67).
- **After:** `journal` is a pass too. The VM boots PID1 with `--log-target=syslog`, which
  reads as `journal` and holds until the first `daemon-reload`, when the drop-in applies.
- **`console`, either time, is a finding:** reopen provisioner#62 with the reading.

## GitHub CLI

Ubuntu's `gh` is 2.45.0 and won't move. The vendored skills need v2.78.0 (`using-github-cli`,
"The gh floor"): below it `pr-merge.sh` refuses to merge on green, and `gh issue view` and
`gh pr edit` fail. So `gh` comes from GitHub's own apt repository (#820), scoped as Tailscale's is.
Only agent sessions and the skills run it, never a unit, so it has no `hold`: a run's maintenance
lane updates it with the rest.

Install in the same session as the pull that brings the knob line, since an origin the knob
doesn't list is a probe finding:

```bash
sudo install -m 644 deploy/apt-keyrings/githubcli-archive-keyring.asc /etc/apt/keyrings/
sudo install -m 644 deploy/apt-sources.d/github-cli.sources /etc/apt/sources.list.d/
sudo install -m 644 deploy/apt-preferences.d/github-cli.pref /etc/apt/preferences.d/
sudo apt-get update
apt-cache policy gh              # candidate from cli.github.com, at 600
apt-get install -s gh            # 1 upgraded, 0 removed
sudo NEEDRESTART_MODE=l apt-get install gh
bash skills/shipping-work/scripts/pr-merge.sh check-pr <n>   # exit 0
```

- **The `gh` pin at 600 is required.** At the catch-all's 100, Ubuntu's 2.45.0 wins at 500.
- **The key file is GitHub's, byte for byte** (`test_gh_apt_origin.py` pins its SHA256).
  `7F38BBB59D064DBCB3D84D725612B36462313325` signs the repository.
  `2C6106201985B60E6C7AC87323F3D4EA75716059` expired 2026-09-05 and does nothing; leave it in, or
  the checksum no longer matches. Check a new key against cli/cli's `docs/install_linux.md`.
- **Rollback:** remove the three files, `sudo apt-get update`, then
  `sudo apt-get install --allow-downgrades gh=2.45.0-1ubuntu0.3`.
