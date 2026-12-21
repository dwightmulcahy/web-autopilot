# Container files

`seccomp-chromium.json` is Docker's default seccomp profile
([moby/profiles](https://github.com/moby/profiles/blob/8c7b0d245fcc96dcb12ded02e1c2a976933cda90/seccomp/default.json),
commit 8c7b0d2) with one rule added at the end: `chroot`, `clone`, `setns` and `unshare` are allowed. Chromium's
sandbox needs them to put each page in its own user, PID and network namespace. Without the profile, Docker's
default blocks them and the app refuses to start browsers (`SandboxUnavailable`); `seccomp=unconfined` would
also work but drops every other restriction.

The host must allow unprivileged user namespaces. On Ubuntu 24.04: `sysctl kernel.apparmor_restrict_unprivileged_userns=0`.

To update: take the new upstream `default.json` and append the same rule (see `tests/test_container_files.py`).
