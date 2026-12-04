# agy-swap

Multi-account switcher for Antigravity CLI (`agy`), with a live quota dashboard.
Switch between Google/Gemini accounts without logging out, and watch every
account's quota in a TUI.

Works on **macOS, Linux and Windows 11** — credentials go through the OS keyring
(Keychain / Secret Service / Credential Manager) with a file fallback, including
SSH sessions where agy never touches the keyring.

> This is a fork of [pr656d/agy-swap](https://github.com/pr656d/agy-swap) adding
> cross-platform support and a corrected quota model. The published PyPI package
> is the upstream one; install from this repository instead (see below).

## Install

`agy-swap` is not published to PyPI from this fork, so every command below
installs **from git**. That matters: `uv tool install agy-swap` would fetch the
upstream release, which only works on macOS.

### uv (recommended)

```bash
uv tool install --from "git+https://github.com/gaoxiang89/agy-swap" agy-swap
```

### pipx

```bash
pipx install "git+https://github.com/gaoxiang89/agy-swap"
```

### Pin a version

Useful for keeping several machines identical:

```bash
uv tool install --from "git+https://github.com/gaoxiang89/agy-swap@v0.6.1" agy-swap

# no tag needed — any commit works
uv tool install --from "git+https://github.com/gaoxiang89/agy-swap@72288cc" agy-swap
```

### From a clone (development)

```bash
git clone https://github.com/gaoxiang89/agy-swap
cd agy-swap
uv tool install --editable --from . agy-swap
```

`--editable` links the source tree into the tool environment, so edits take
effect immediately without reinstalling. Drop it if you want a stable snapshot;
then re-run with `--refresh` after pulling changes.

### Windows: command not found?

uv installs to `%USERPROFILE%\.local\bin`. If `agyswap` is not on `PATH`:

```powershell
uv tool update-shell
```

### Update

```bash
agyswap upgrade              # alias: agyswap update
agyswap upgrade --dry-run    # print the commands without running them
```

`agyswap upgrade` works out how it was installed and runs that tool:

| Installed with | What runs |
|---|---|
| `uv tool install` | `uv tool upgrade agy-swap` |
| `pipx install` | `pipx upgrade agy-swap` |
| `--editable` from a clone | `git pull --ff-only` in the clone, then the uv/pipx step |

Both re-resolve from the recorded git source, so they never swap in the
macOS-only PyPI release. An install pinned to a tag or commit stays on it;
re-run the install command with a newer revision, or without one, to move on.

On Windows the upgrade finishes in a separate console window (or in the
background with a log file over SSH / non-interactive terminals) after the
`agyswap upgrade` launcher exits, so it never collides with your shell prompt.
Other `agyswap` processes can still hold the launcher open.
If uv updates the package and every existing launcher matches the upgraded
environment, `agyswap upgrade` reports success. For a launcher that needs
replacement, retry with `uv tool upgrade --reinstall agy-swap` once the
process holding it has exited.

## First run

```bash
agyswap doctor               # what agy-swap can see: keyring, token, identity
agyswap login                # sign in to a new account in isolation
agyswap statusline --setup   # enable live quota (see "Quota data")
agyswap                      # open the dashboard
```

`agyswap login` opens agy's Google sign-in flow using a temporary Gemini root
and file-only credentials. After you complete sign-in, it saves the account
and prints the `agyswap run <account>` command to start a session with it.
This leaves running agy sessions, the shared keyring, and the default token
files alone. It requires a version of agy with `agy acp --login`.

To import existing agy logins, run `agyswap add`.

`agyswap add` registers **every** live login it can see, not just the newest
one. An agy install can hold two different accounts at once — for example a
desktop login in Credential Manager next to an SSH login in the token file —
and both are captured in a single run; the output names the store each account
came from. Duplicate copies of the same token collapse into one account.

Backups outlive the registry: if `~/.agy-swap/sequence.json` is lost or reset,
`agyswap recover` re-registers every account whose token is still in
`~/.agy-swap/credentials/`, keeping the old slot number where it is free.
`agyswap doctor` reports any unregistered backups it finds.

## Usage

```bash
agyswap login                  # sign in to a new account in isolation
agyswap add                    # capture the live agy login(s) as accounts
agyswap recover               # re-adopt accounts from orphaned token backups
agyswap list                   # list accounts, tokens and quota
agyswap switch                 # rotate to the next enabled account
agyswap switch 2               # by slot number
agyswap switch user@gmail.com  # by email
agyswap switch work            # by alias
agyswap run 2                  # launch agy with #2's isolated credentials
agyswap run work --print "hi"  # pass arguments through to agy
agyswap sync                   # restore the token file agy uses over SSH
agyswap disable 2              # hold out of rotation (keeps credentials)
agyswap enable 2
agyswap alias 2 work
agyswap alias 2 --unset
agyswap remove 2
agyswap remove 1 2             # remove both slots as numbered before the command
agyswap renumber               # close gaps left by older versions
agyswap doctor                 # what agy-swap can see on this machine
```

Run `agyswap` with no arguments for the interactive dashboard.
Removing accounts closes gaps in the remaining slot numbers while preserving rotation order.

### Dashboard

| Key | Action |
|-----|--------|
| `s` | Switch accounts |
| `w` | Watch screen |
| `a` | Add current account |
| `f` | Refresh now |
| `j` / `k` | Move |
| `q` | Back / quit |

### Isolated profiles (`agyswap run`)

`agyswap switch` rewrites the shared token that the next plain `agy` will
read. It stops before writing if a running agy session might still refresh
that token and reports its PID. Only sessions confirmed to use both an
isolated directory and file-only credentials are allowed to keep running;
unreadable or ambiguous process information fails closed and blocks the
switch. Exit the listed sessions and retry the switch.
`agyswap switch --kill <account>` closes the listed sessions for you (a normal
terminate request, then a force-kill if one ignores it) and then switches. It
fails before touching the token if a session survives, so you can still close
it manually.

`agyswap switch --force <account>` bypasses the check and keeps those sessions
running, so they can still overwrite the shared login on refresh. The check
is only a snapshot of local processes, not a lock, so it cannot cover sessions
started afterward. For long-running or concurrent multi-account work, use
separate `agyswap run` profiles rather than relying on `switch --force`.
`--kill` and `--force` cannot be combined.

When several accounts must stay online at the same time, `agyswap run` gives
one account a private Gemini root and launches agy against it:

```bash
agyswap run 2                  # interactive session as account #2
agyswap run 2 acp              # ACP server as account #2
agyswap run 2 --print "hello"  # pass agy options after the id
agyswap run work --model ...   # aliases work too
```

What a profile contains:

```text
~/.agy-swap/profiles/<account-hash>/gemini/
  antigravity-cli/antigravity-oauth-token   <- this account's token
  antigravity-cli/settings.json             <- copied once from the default root
  antigravity-cli/...                        <- history, plugins, logs
```

agy is launched as `agy --gemini_dir=<profile>` and with
`AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`. Both parts matter:

- `--gemini_dir` is agy's hidden global switch for the Gemini root. It is not
  `AGY_GEMINI_DIR`, which only changes agy-swap's view and is ignored by agy.
- The OS keyring has a single global target (`gemini:antigravity`) that is not
  namespaced by config directory. Forcing file storage is what keeps profiles
  from sharing it.

Each account has its own token file and refreshes within that profile.
`agyswap run` reuses an existing credential for the account. Two sessions for
the same account share the profile, so agy's refresh behavior still applies.

Notes:

- Each profile has its own conversation history, plugins and settings.
  `settings.json` is seeded once from the default root; later changes stay in
  that profile.
- The `--gemini_dir` flag is hidden and verified against agy 1.5.19. Check
  `agy acp --help | grep gemini` after an agy upgrade.
- Set `AGY_EXE` if agy is installed somewhere `PATH` does not cover.
- Refreshed tokens are copied back into `~/.agy-swap/credentials/` when the
  session exits, so the existing backup and `switch` workflow stays current.
- The profile directory uses a hash of the account email and stays in place
  when slots are renumbered. Removing an account deletes its profile token
  and keeps its history and settings.
- `agyswap run` reserves agy's `gemini_dir`, `app_data_dir` and `cli_dir_name`
  flags. Launcher messages go to stderr so stdout carries agy's output.

## Platform support

| | macOS | Linux | Windows 11 |
|---|---|---|---|
| Credential store | Keychain (`security`) | Secret Service (`secret-tool`) | Credential Manager (`advapi32`) |
| Keyring entry created by agy | yes | no (file only) | yes |
| File fallback | yes | yes | yes |
| No extra dependencies | yes | yes | yes |
| Verified | code path only | full suite + CLI + TUI + Secret Service | full suite + CLI + TUI + WinCred |

Nothing outside the standard library is used for credential access: the Windows
backend talks to `advapi32` directly through `ctypes`, and the Linux backend
shells out to `secret-tool` (part of `libsecret`) when it exists.

On Linux agy itself only writes its token file — its binary contains WinCred
support but no Secret Service code — so agy-swap never *creates* a Secret Service
entry there. It only keeps one in sync if it already exists. Windows (WinCred)
and macOS (Keychain) entries are written normally.

If no keyring is usable (containers, WSL without a session bus, minimal Linux),
agy-swap falls back to agy's own token file and keeps working. Force that mode
with `AGYSWAP_DISABLE_KEYRING=1`.

Run `agyswap doctor` to see exactly which path is in use:

```
  keyring        wincred · available
  token          keyring:wincred · 53m left
  identity       you@example.com
  accounts       2
  quota cache    schema 2 · 2 entry(ies)
```

## Quota data

agy is the only source. It pushes a JSON blob to its configured status-line
command ~3x/second, and that blob contains the real, windowed quota —
`gemini-5h`, `gemini-weekly`, `3p-5h`, `3p-weekly` (plus `gemini-argon-wtu-weekly`
on plans that include Gemini 4 Argon) — with no token and no network involved.

Wire it up in one command:

```bash
agyswap statusline --setup --install
```

That writes a tiny `agy-statusline` launcher next to the `agyswap` executable and
prints the `statusLine` block to paste into `~/.gemini/settings.json`:

```json
"statusLine": {
  "type": "",
  "command": "agy-statusline",
  "enabled": true
}
```

Restart agy afterwards — it reads `settings.json` at startup. From then on, quota
updates itself while you work.

The launcher exists because agy may spawn that command through a shell or
directly; a single bare word with no arguments behaves the same either way,
whereas `python -m agyswap.statusline` is unreliable under `uv tool`/`pipx`
installs (the module lives in an isolated environment, not in agy's `python`).

Already have a status-line script? Chain it — both run from the same stdin, and
your script's output is forwarded verbatim:

```bash
agyswap statusline --setup --install --chain "agy-tps-statusline.bat"   # Windows
agyswap statusline --setup --install --chain "agy-tps-statusline"       # Linux
```

Readings are cached per account with their age, so once you have been on an
account its usage stays visible after you switch away.

> **Why not call Google's quota API?** Because it does not answer for this
> product. `cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` returns
> `403 PERMISSION_DENIED — "You do not have a valid license of this product"` for
> Antigravity accounts, while `loadCodeAssist` on the same host accepts the same
> token and reports the tier as `UNSUPPORTED_CLIENT` ("migrate to the Antigravity
> suite"). Earlier versions probed that endpoint; it cost a request per minute
> per account and mislabelled healthy accounts as "expired".

## Limitations

- **Switching does not affect a running agy session.** agy reads its token at
  startup and caches it in memory. Exit the session (or open a new terminal) for
  the change to take effect.
- **`agyswap run` profiles do not share history or plugins.** Each profile is a
  separate Gemini root; only `settings.json` is seeded from the default root.
  Use `agyswap run` for concurrent sessions, and plain `agy` when one account
  at a time is enough.
- **A desktop keyring refresh can remove the SSH token file.** File-only
  storage gives desktop, SSH and ACP the same primary credential. See
  [SSH and headless sessions](#ssh-and-headless-sessions) for setup and recovery.
- **Quota is only known for accounts agy has reported on.** An account never used
  since you installed agy-swap shows `no samples yet` rather than a guess.
- **Each machine has its own data.** `~/.agy-swap` (registry, backups, cache) is
  per-machine; it is not synced. A WSL install and a Windows install keep
  separate account lists.
- Credential backups use Base64 encoding. agy-swap creates its credential
  files with `0600` on POSIX and a private ACL on Windows. Protect the profile
  and backup directories as you would any other plaintext credentials.

## How it works

- Backs up the OAuth token per account in `~/.agy-swap/credentials/`
- In file-only mode, switching writes the primary token before committing the
  active account. agy-swap also attempts to update the compatibility file and
  recovery mirror. With keyring access enabled, it updates that store too.
- `agyswap run` gives one account its own Gemini root and launches agy with
  `--gemini_dir` plus file-only token storage. Concurrent sessions for different
  accounts use separate files. Refreshed tokens are folded back into the backups.
- Account identity is read from the token itself — the signed `id_token` JWT in
  the file, the `id_token_email` field some agy builds write to the Credential
  Manager, or Google's `userinfo` endpoint when a store keeps neither — so it
  does not depend on any bookkeeping file agy may drop
- Rejects a switch whose stored token belongs to a different account than the
  slot claims (prevents silently swapping in the wrong login)

agy reads the OS keyring first, but switches to a file whenever the keyring is
unreachable. agy 1.5.x treats an SSH session as exactly that case on every
platform, and on Windows the keyring is also unusable at the OS level there
(`ERROR_NO_SUCH_LOGON_SESSION`), so the file token is the only way in:

| Data | Path |
|---|---|
| Active token (primary) | OS keyring, target `gemini:antigravity` |
| File token agy uses over SSH, in containers, and after a keyring failure | `~/.gemini/antigravity-cli/antigravity-oauth-token` |
| Token file kept for older builds and third-party tools | `~/.gemini/jetski-standalone-oauth-token` |
| SSH mirror (agy-swap) | `~/.agy-swap/ssh-token.json` |
| Legacy account pointer | `~/.gemini/google_accounts.json` (only `active` is touched) |
| Credential backups | `~/.agy-swap/credentials/` |
| Isolated profiles | `~/.agy-swap/profiles/<account-hash>/gemini/` |
| Account registry | `~/.agy-swap/sequence.json` |
| Quota cache | `~/.agy-swap/cache/quota.json` |

### SSH and headless sessions

agy uses its primary file when `SSH_CONNECTION`, `SSH_CLIENT`, or `SSH_TTY` is
set. To have Windows desktop apps use the same file, run `agyswap setup` or
set these user-level variables. Then restart the terminals and ACP clients
that launch agy.

```powershell
[Environment]::SetEnvironmentVariable('AGY_CLI_FORCE_FILE_TOKEN_STORAGE', '1', 'User')
[Environment]::SetEnvironmentVariable('AGYSWAP_DISABLE_KEYRING', '1', 'User')
```

Sign in on the desktop and run `agyswap add` to register the default account
and save recovery credentials. SSH into the same Windows user and start `agy`
directly. For ACP, use `agy acp` with the default directories to share the login
or `agyswap run <account> acp` to use an isolated profile. Native agy writes to
the profile directory, so its access permissions matter for files it creates.

Use `agyswap sync --if-missing` to recover a missing or invalid primary file.
In file-only mode, close any shared CLI or ACP sessions first. Recovery uses
the identity of the primary file when it can read it, then the recorded default
account when the file is unavailable. If the sources disagree and no account
has been recorded, select a managed account with `agyswap switch <account>`.
Use `agyswap doctor` to inspect the primary file and backup sources.

For a one-time transition from Credential Manager, run `agyswap sync` from a
desktop shell with keyring access before enabling the file-only variables.

### Environment overrides

| Variable | Effect |
|---|---|
| `AGY_GEMINI_DIR` | agy-swap's view of agy's config root (default `~/.gemini`). agy itself ignores this; use agy's `--gemini_dir` flag to move agy. |
| `AGYSWAP_DATA_DIR` | agy-swap's data root (default `~/.agy-swap`) |
| `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` | `1` makes agy use its primary token file in desktop and ACP sessions |
| `AGYSWAP_DISABLE_KEYRING` | `1` makes agy-swap skip OS keyring reads and writes |
| `AGY_EXE` | agy executable used by `agyswap run` (default: `PATH`) |
| `AGYSWAP_PROFILE_EMAIL` | set automatically by `agyswap run` for quota attribution |

## Development

```bash
git clone https://github.com/gaoxiang89/agy-swap
cd agy-swap
uv tool install --editable --from . agy-swap
python -m unittest discover -s tests -t .
```

The suite runs against a throwaway home directory; it never touches your real
credentials, and the Windows keyring test uses a separate credential target that
it deletes afterwards.

## Uninstall

```bash
uv tool uninstall agy-swap     # or: pipx uninstall agy-swap
rm -rf ~/.agy-swap             # drop accounts, backups and cache
```

## Requirements

- Python 3.10+ (uv and pipx fetch a suitable interpreter automatically)
- Antigravity CLI (`agy`) installed and logged in

## Acknowledgements

Fork of [pr656d/agy-swap](https://github.com/pr656d/agy-swap), itself inspired by
[claude-swap](https://github.com/realiti4/claude-swap).

## License

MIT
