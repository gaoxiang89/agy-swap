"""Account registry and switching logic.

This module owns *what* gets swapped; :mod:`agyswap.credentials` owns *how* the
platform stores it.  Keeping that split is what lets the same logic run on
macOS (Keychain), Windows (Credential Manager) and Linux (Secret Service).
"""

from __future__ import annotations

import json
from dataclasses import replace
from functools import wraps
from pathlib import Path
from typing import Optional

import psutil

from agyswap import credentials, paths, quota
from agyswap.locking import exclusive_file_lock
from agyswap.models import Account, SequenceData, now_iso
from agyswap.processes import shared_agy_pids, terminate_pids


class AgyError(Exception):
    pass


class AccountNotFoundError(AgyError):
    pass


def _registry_mutation(method):
    @wraps(method)
    def update(self, *args, **kwargs):
        with exclusive_file_lock(paths.BACKUP_ROOT / ".sequence.lock"):
            self.reload()
            return method(self, *args, **kwargs)

    return update


def _read_json(path) -> Optional[dict]:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path, data: dict) -> None:
    credentials.atomic_write(path, json.dumps(data, indent=2))


# ---------------------------------------------------------------------------
# identity helpers
# ---------------------------------------------------------------------------


def _email_from_oauth_creds() -> Optional[str]:
    """Last-resort email hint from an old agy install."""
    data = _read_json(paths.OAUTH_CREDS_PATH)
    if not data:
        return None
    id_token = data.get("id_token")
    claims = credentials._jwt_claims(id_token)
    email = claims.get("email")
    return email if isinstance(email, str) and email else None


def _legacy_active_email() -> Optional[str]:
    data = _read_json(paths.GOOGLE_ACCOUNTS_PATH)
    if not data:
        return None
    active = data.get("active")
    return active if isinstance(active, str) and active else None


def current_email(*, allow_network: bool = True) -> Optional[str]:
    """Which account agy is actually logged in as.

    The signed ``id_token`` inside the stored token is authoritative and works
    offline; legacy bookkeeping files are only consulted when it is absent.
    """
    token, _source = credentials.read_token()
    if token:
        email = credentials.email_from_token(token, allow_network=allow_network)
        if email:
            return email
    if credentials.file_only_mode() or credentials.ssh_session():
        return None
    return _legacy_active_email() or _email_from_oauth_creds()


def _write_google_accounts(active: str) -> None:
    """Update the legacy ``active`` pointer without discarding ``old``.

    agy >= 1.4 no longer reads this file, but older builds do, and clobbering
    their history list was gratuitous.  Read-modify-write keeps both happy.
    """
    data = _read_json(paths.GOOGLE_ACCOUNTS_PATH) or {}
    if not isinstance(data.get("old"), list):
        data["old"] = []
    data["active"] = active
    _write_json(paths.GOOGLE_ACCOUNTS_PATH, data)


# ---------------------------------------------------------------------------
# switcher
# ---------------------------------------------------------------------------


class AgySwitcher:
    def __init__(self) -> None:
        self._ensure_dirs()
        self._seq = self._load_sequence()

    # -- storage ----------------------------------------------------------

    def _ensure_dirs(self) -> None:
        for directory in (paths.BACKUP_ROOT, paths.CREDENTIALS_DIR):
            directory.mkdir(parents=True, exist_ok=True)
            credentials.secure_dir(directory)

    def _load_sequence(self) -> SequenceData:
        data = _read_json(paths.SEQUENCE_FILE)
        if data is None:
            return SequenceData()
        try:
            return SequenceData.from_dict(data)
        except Exception:
            return SequenceData()

    def _save_sequence(self) -> None:
        self._seq.last_updated = now_iso()
        _write_json(paths.SEQUENCE_FILE, self._seq.to_dict())

    def reload(self) -> None:
        """Re-read the registry so external edits (another CLI call) are seen."""
        self._seq = self._load_sequence()

    # -- lookup -----------------------------------------------------------

    def _next_number(self) -> int:
        if not self._seq.accounts:
            return 1
        return max(self._seq.accounts.keys()) + 1

    def _find_account_by_email(self, email: str) -> Optional[Account]:
        lowered = email.lower()
        for account in self._seq.accounts.values():
            if account.email.lower() == lowered:
                return account
        return None

    def _find_account_by_number(self, number: int) -> Optional[Account]:
        return self._seq.accounts.get(number)

    def _active_account(self) -> Optional[Account]:
        """The account ``sync`` falls back to when no live token exists."""
        if self._seq.active_email:
            account = self._find_account_by_email(self._seq.active_email)
            if account and not account.disabled:
                return account
        for number in self._seq.sequence:
            account = self._seq.accounts.get(number)
            if account and not account.disabled:
                return account
        return None

    def _save_backup_if_fresher(
        self, owner: Account, content: str, *, required: bool = False
    ) -> None:
        """Persist ``content`` to ``owner``'s backup without clobbering a newer copy."""
        existing = credentials.read_token_backup(owner.credential_number, owner.email)
        if existing == content:
            return
        if existing:
            cand_exp = credentials.token_expiry(content)
            exist_exp = credentials.token_expiry(existing)
            if exist_exp is not None and (cand_exp is None or cand_exp < exist_exp):
                return
        try:
            credentials.save_token_backup(owner.credential_number, owner.email, content)
        except OSError:
            if required:
                raise

    def _resolve_account(self, identifier: str) -> Account:
        try:
            account = self._find_account_by_number(int(identifier))
        except ValueError:
            account = None
        if account:
            return account
        account = self._find_account_by_email(identifier)
        if account:
            return account
        for candidate in self._seq.accounts.values():
            if candidate.alias and candidate.alias.lower() == identifier.lower():
                return candidate
        raise AccountNotFoundError(f"No account found: {identifier}")

    # -- queries ----------------------------------------------------------

    def list_accounts(self) -> list[dict]:
        seq = self._load_sequence()
        active_email = current_email()
        cache = quota.load_cache()
        rows: list[dict] = []
        for number in seq.sequence:
            account = seq.accounts.get(number)
            if not account:
                continue
            details = quota.describe(account.email, cache)
            rows.append(
                {
                    "number": number,
                    "email": account.email,
                    "alias": account.alias,
                    "disabled": account.disabled,
                    "active": bool(
                        active_email and account.email.lower() == active_email.lower()
                    ),
                    "has_token": credentials.read_token_backup(
                        account.credential_number, account.email
                    ) is not None,
                    "quota_windows": details["windows"],
                    "quota_status": details["status"],
                    "quota_detail": details["detail"],
                    "quota_fetched_at": details["captured_at"],
                }
            )
        return rows

    def status(self) -> dict:
        active_email = current_email()
        if not active_email:
            return {"active": None, "message": "No active agy login found."}
        account = self._find_account_by_email(active_email)
        return {
            "active": active_email,
            "managed": account is not None,
            "number": account.number if account else None,
        }

    @_registry_mutation
    def sync(self, *, if_missing: bool = False) -> dict:
        """Restore agy's primary token file, preserving identity in file-only mode."""
        target = paths.SSH_TOKEN_PATH
        create_primary = if_missing and not target.exists()
        primary = credentials.read_wrapped_token(target)
        present = {
            "status": "present", "source": None, "email": None,
            "path": str(target), "targets": [],
        }
        if if_missing and primary:
            return present

        file_only = credentials.file_only_mode()
        if file_only:
            self._ensure_shared_agy_idle()
            primary = credentials.read_wrapped_token(target)
            if if_missing and primary:
                return present
        source, content, email = self._recovery_token(primary, file_only=file_only)
        if if_missing and credentials.has_wrapped_token(target):
            return present
        try:
            written = credentials.write_token(content, require_primary=True, create_primary=create_primary)
        except FileExistsError as exc:
            if create_primary and credentials.has_wrapped_token(target):
                return present
            raise AgyError(f"The primary token file changed during recovery: {target}") from exc
        except OSError as exc:
            raise AgyError(f"Could not write the primary token file: {exc}") from exc
        if str(target) not in written:
            raise AgyError(f"Could not write the primary token file: {target}")

        if email:
            owner = self._find_account_by_email(email)
            if owner:
                self._save_backup_if_fresher(owner, content)
            active = owner.email if owner else (email if file_only else None)
            self._record_active(email, active=active)

        return {
            "status": "synced",
            "source": source,
            "email": email,
            "path": str(target),
            "targets": written,
        }

    def _recovery_token(self, primary: Optional[str], *, file_only: bool) -> tuple[str, str, Optional[str]]:
        live = credentials.live_tokens()
        if primary and file_only:
            # Inventory deduplicates by payload, so it can label the primary
            # token as a different store when both contain the same bytes.
            live = [(source, token) for source, token in live if token != primary]
            live.append((str(paths.SSH_TOKEN_PATH), primary))

        expected = (
            credentials.email_from_token(primary, allow_network=False)
            if primary else self._seq.active_email
        )
        account = self._find_account_by_email(expected) if file_only and expected else None
        if not file_only:
            account = self._active_account()

        candidates: list[tuple[str, str, Optional[str]]] = []
        if account:
            if file_only:
                profile = paths.profile_gemini_dir(account.email)
                token = self._matching_profile_token(account, profile)
                if token:
                    candidates.append((f"profile:{account.email}", token, account.email))
            backup = credentials.read_token_backup(
                account.credential_number, account.email
            )
            if backup:
                email = credentials.email_from_token(backup, allow_network=False)
                candidates.append((f"backup:{account.email}", backup, email or account.email))
        mirror = credentials.read_token_mirror()
        if mirror:
            live.insert(0, (str(paths.SSH_TOKEN_MIRROR), mirror))
        candidates.extend(
            (source, token, credentials.email_from_token(token, allow_network=False))
            for source, token in live
        )

        if file_only:
            if expected:
                candidates = [
                    item for item in candidates if item[2] and item[2].casefold() == expected.casefold()
                ]
            elif primary:
                # Its identity is unknown, so only reuse the primary itself.
                return str(paths.SSH_TOKEN_PATH), primary, None
            elif len({email.casefold() if email else token
                      for _, token, email in candidates}) > 1:
                raise AgyError("Recovery sources disagree on the account. "
                               "Use 'agyswap switch <account>' to select the default login.")

        if not candidates:
            if file_only and expected:
                raise AgyError(f"No recovery token for {expected}. "
                               "Log in again or select a managed account with 'agyswap switch'.")
            raise AgyError(
                "No token available to sync. Log in with agy on a desktop "
                "session, run 'agyswap add' there, then run 'agyswap sync'."
            )

        # Stable ties prefer live stores, then the mirror, then backups.
        return max(reversed(candidates), key=lambda item: credentials.token_expiry(item[1]) or 0.0)

    def _record_active(self, email: str, *, active: Optional[str]) -> None:
        try:
            if active and self._seq.active_email != active:
                self._seq.active_email = active
                self._save_sequence()
            _write_google_accounts(email)
        except OSError as exc:
            raise AgyError(f"The token was written, but account bookkeeping could not be updated: {exc}") from exc

    # -- isolated profiles ------------------------------------------------

    def profile_dir(self, identifier: str) -> Path:
        """Gemini root ``agyswap run`` will pass to agy for this account."""
        account = self._resolve_account(identifier)
        return paths.profile_gemini_dir(account.email)

    def _matching_profile_token(
        self, account: Account, profile: Path, *, primary_only: bool = False
    ) -> Optional[str]:
        primary, _ = credentials.profile_token_paths(profile)
        token = credentials.read_wrapped_token(primary)
        if not token and not primary_only:
            token = credentials.read_profile_token(profile)
        email = credentials.email_from_token(token, allow_network=False)
        if email and email.casefold() != account.email.casefold():
            return None
        return token

    @_registry_mutation
    def prepare_profile(self, identifier: str) -> dict:
        """Materialize one account's token into its own Gemini root.

        This deliberately does **not** touch the shared keyring or the default
        ``~/.gemini`` files: plain ``agy`` keeps using exactly what it used
        before, while ``agyswap run`` gets a private credential store.
        """
        account = self._resolve_account(identifier)
        profile = paths.profile_gemini_dir(account.email)
        primary, _ = credentials.profile_token_paths(profile)
        create_only = not primary.exists()
        existing = self._matching_profile_token(account, profile, primary_only=True)

        backup = credentials.read_token_backup(account.credential_number, account.email)
        backup_email = credentials.email_from_token(backup, allow_network=False)
        if backup_email and backup_email.casefold() != account.email.casefold():
            raise AgyError(
                f"Stored token for {account.email} actually belongs to {backup_email}. "
                f"Log in to {account.email} in agy and run 'agyswap add' to fix."
            )

        # Starting another session normally reuses the primary. A newer backup
        # may carry a different refresh grant after a fresh login.
        backup_grant = credentials.refresh_token(backup)
        existing_grant = credentials.refresh_token(existing)
        use_backup = (credentials.token_expiry(backup) or 0) > (credentials.token_expiry(existing) or 0) and (
            (backup_grant and backup_grant != existing_grant)
            or (not existing_grant and credentials.token_is_expired(existing))
        )
        token = backup
        if not existing:
            fallback = self._matching_profile_token(account, profile)
            token = max(filter(None, (fallback, backup)), default=None,
                        key=lambda item: credentials.token_expiry(item) or 0)
        if not existing and not token:
            raise AgyError(f"No stored token for {account.email}. Run 'agyswap login' first.")

        written: list[str] = []
        try:
            profile.mkdir(parents=True, exist_ok=True)
            credentials.secure_dir(profile)
            if existing and not use_backup:
                self._save_backup_if_fresher(account, existing)
            else:
                latest = self._matching_profile_token(account, profile, primary_only=True)
                if latest and latest != existing:
                    self._save_backup_if_fresher(account, latest)
                else:
                    try:
                        written = credentials.write_profile_token(profile, token, create_only=create_only)
                    except FileExistsError:
                        if not create_only or not self._matching_profile_token(
                            account, profile, primary_only=True
                        ):
                            raise
        except OSError as exc:
            raise AgyError(
                f"Could not write the isolated token for {account.email}: {exc}"
            ) from exc

        seeded = credentials.seed_profile_config(profile)
        return {
            "number": account.number,
            "email": account.email,
            "profile": str(profile),
            "targets": written,
            "seeded": seeded,
        }

    @_registry_mutation
    def capture_profile(self, email: str, profile: Path) -> dict:
        """Save the token from the account and directory selected at launch."""
        account = self._find_account_by_email(email)
        if not account:
            raise AccountNotFoundError(f"No account found: {email}")
        primary, _ = credentials.profile_token_paths(profile)
        token = credentials.read_wrapped_token(primary) or credentials.read_profile_token(profile)
        result = {
            "number": account.number,
            "email": account.email,
            "profile": str(profile),
            "captured": False,
        }
        if not token:
            result["reason"] = "no token in profile"
            return result

        email = credentials.email_from_token(token, allow_network=False)
        if email and email.lower() != account.email.lower():
            result["reason"] = f"profile token belongs to {email}"
            return result

        self._save_backup_if_fresher(account, token)
        result["captured"] = True
        result["expiry"] = credentials.token_expiry(token)
        return result

    # -- mutations --------------------------------------------------------

    def add_current(self, email_override: Optional[str] = None) -> Account:
        """Capture the newest live login (see :meth:`add_sources`)."""
        return self.add_sources(email_override=email_override)[-1][1]

    @_registry_mutation
    def add_sources(
        self, email_override: Optional[str] = None
    ) -> list[tuple[str, Account]]:
        """Capture every distinct agy login currently live on this machine.

        agy keeps more than one credential store -- Credential Manager on
        Windows, a token file for the CLI -- and a machine logged in from two
        contexts (a desktop session and an SSH session, say) can hold two
        *different* accounts at once.  Taking only the freshest token would
        silently drop the other, so every distinct token is registered, oldest
        first; when two sources carry the same account the newest backup wins.
        """
        tokens = credentials.live_tokens()
        if not tokens:
            raise AgyError(
                "No agy token found. Log in with agy first, then run 'agyswap add'."
            )
        file_only = credentials.file_only_mode()
        primary_source = str(paths.SSH_TOKEN_PATH)
        if file_only:
            primary = credentials.read_wrapped_token(paths.SSH_TOKEN_PATH)
            if primary:
                tokens = [(source, token) for source, token in tokens if token != primary]
                tokens.append((primary_source, primary))
        if email_override and len(tokens) > 1:
            found = ", ".join(
                f"{credentials.email_from_token(text) or 'unknown'} ({source})"
                for source, text in tokens
            )
            raise AgyError(
                f"Multiple live logins found: {found}. --email cannot say which "
                f"one it names; run 'agyswap add' without --email, then "
                f"'agyswap alias' to give them labels."
            )
        return [
            (source, self._register_token(
                text, email_override, activate=not file_only or source == primary_source
            ))
            for source, text in tokens
        ]

    @_registry_mutation
    def import_profile_login(self, profile: Path) -> Account:
        """Register a fresh isolated login without activating it."""
        token = credentials.read_profile_token(profile)
        if not token:
            raise AgyError("The isolated agy login did not produce a usable token.")
        return self._register_token(token, None, isolated=True, activate=False)

    def _register_token(
        self, token: str, email_override: Optional[str], *,
        activate: bool, isolated: bool = False,
    ) -> Account:
        verified = credentials.email_from_token(token)
        if isolated and not verified:
            raise AgyError("Could not determine the email for the isolated agy login.")

        # The token's signed identity outranks a typed-in label.  Accepting a
        # mismatching override would create an account whose backup can never
        # be activated (the switch-time guard would reject it), so refuse early
        # and point at the right tool.
        if (
            email_override
            and verified
            and email_override.lower() != verified.lower()
        ):
            raise AgyError(
                f"This token belongs to {verified}, not {email_override}. "
                f"Run 'agyswap add' without --email, then "
                f"'agyswap alias' to give it a label."
            )

        email = (
            email_override
            or verified
            or _legacy_active_email()
            or _email_from_oauth_creds()
            or f"account-{self._next_number()}"
        )

        account = self._find_account_by_email(email)
        if account:
            # Only overwrite when the token's identity is confirmed, so a
            # half-finished login can never corrupt a good backup.
            if not verified:
                return account
            self._save_backup_if_fresher(account, token, required=isolated)
            account.updated_at = now_iso()
        else:
            number = self._next_number()
            last_backup = max(
                (entry.credential_number for entry in self._seq.accounts.values()),
                default=0,
            )
            account = Account(number=number, email=email, backup_number=max(number, last_backup + 1))
            credentials.save_token_backup(account.credential_number, email, token)
            self._seq.accounts[number] = account
            if number not in self._seq.sequence:
                self._seq.sequence.append(number)

        if activate:
            self._seq.active_email = account.email
        self._save_sequence()
        if activate and (credentials.file_only_mode() or paths.SSH_TOKEN_MIRROR.exists()):
            credentials.write_token_mirror(token)
        return account

    def orphan_backups(self) -> list[dict]:
        """Backups on disk whose account is not in the registry, oldest first."""
        known = {account.email.lower() for account in self._seq.accounts.values()}
        orphaned: list[dict] = []
        for entry in credentials.scan_token_backups():
            email = self._backup_email(entry)
            if email and email.lower() not in known:
                orphaned.append(entry)
        orphaned.sort(key=lambda entry: (entry["expiry"] or 0.0, entry["number"]))
        return orphaned

    @_registry_mutation
    def recover_accounts(self) -> list[Account]:
        """Re-adopt backups whose registry entry was lost.

        The account list lives in ``sequence.json`` while the tokens live in
        ``~/.agy-swap/credentials``; losing the former used to mean losing the
        list even though every token was still on disk.  Each backup whose
        account is not registered is adopted again, keeping the slot number
        encoded in its file name when that slot is still free.
        """
        recovered: list[Account] = []
        touched = False
        for entry in credentials.scan_token_backups():
            email = self._backup_email(entry)
            if not email:
                continue
            existing = self._find_account_by_email(email)
            if existing:
                # A stale copy of a managed account: only adopt it when it is
                # actually newer than the backup already registered.
                stored = credentials.read_token_backup(
                    existing.credential_number, existing.email
                )
                stored_expiry = credentials.token_expiry(stored) if stored else None
                if entry["expiry"] and (
                    stored_expiry is None or entry["expiry"] > stored_expiry
                ):
                    credentials.save_token_backup(
                        existing.credential_number, existing.email, entry["token"]
                    )
                    existing.updated_at = now_iso()
                    touched = True
                continue

            number = entry["number"]
            if number in self._seq.accounts:
                number = self._next_number()
            account = Account(number=number, email=email, backup_number=entry["number"])
            self._seq.accounts[number] = account
            self._seq.sequence.append(number)
            credentials.save_token_backup(account.credential_number, email, entry["token"])
            recovered.append(account)
            touched = True

        if touched:
            self._seq.sequence.sort()
            self._save_sequence()
        return recovered

    @staticmethod
    def _backup_email(entry: dict) -> Optional[str]:
        return entry["email"] or credentials.email_from_backup_slug(entry["slug"])

    def remove_account(self, identifier: str) -> Account:
        return self.remove_accounts([identifier])[0]

    @_registry_mutation
    def remove_accounts(self, identifiers: list[str]) -> list[Account]:
        removed = {}
        for identifier in identifiers:
            account = self._resolve_account(identifier)
            removed[account.number] = account
        self._renumber(exclude=set(removed))
        removed_emails = {account.email.lower() for account in removed.values()}
        for account in removed.values():
            credentials.delete_token_backup(account.credential_number, account.email)
            # The profile may still hold a live token after the account leaves
            # the registry.  Drop the credential; keep history and settings.
            credentials.delete_profile_token(paths.profile_gemini_dir(account.email))
        mirror = credentials.read_token_mirror()
        if mirror:
            mirror_email = credentials.email_from_token(mirror, allow_network=False)
            if mirror_email and mirror_email.lower() in removed_emails:
                credentials.delete_token_mirror()
        return list(removed.values())

    @_registry_mutation
    def renumber(self) -> int:
        return self._renumber(exclude=set())

    def _renumber(self, *, exclude: set[int]) -> int:
        ordered = dict.fromkeys([*self._seq.sequence, *self._seq.accounts])
        remaining = [
            self._seq.accounts[number] for number in ordered
            if number in self._seq.accounts and number not in exclude
        ]
        accounts = {
            number: replace(account, number=number, backup_number=account.credential_number)
            for number, account in enumerate(remaining, start=1)
        }
        changed = sum(account.number != number for number, account in enumerate(remaining, 1))
        if exclude or list(accounts) != self._seq.sequence or changed:
            previous = self._seq
            removed_emails = {
                previous.accounts[n].email.lower()
                for n in exclude
                if n in previous.accounts
            }
            active_email = (
                None
                if previous.active_email and previous.active_email.lower() in removed_emails
                else previous.active_email
            )
            self._seq = replace(
                previous,
                active_email=active_email,
                accounts=accounts,
                sequence=list(accounts),
            )
            try:
                self._save_sequence()
            except OSError:
                self._seq = previous
                raise
        return changed

    @_registry_mutation
    def set_disabled(self, identifier: str, disabled: bool) -> Account:
        account = self._resolve_account(identifier)
        account.disabled = disabled
        account.updated_at = now_iso()
        self._save_sequence()
        return account

    @_registry_mutation
    def switch(
        self,
        identifier: Optional[str] = None,
        *,
        force: bool = False,
        kill_running: bool = False,
    ) -> dict:
        killed: list[int] = []
        if kill_running:
            killed = self._close_shared_agy()
        elif not force:
            self._ensure_shared_agy_idle()
        if identifier is None:
            target = self._next_enabled_account()
        else:
            target = self._resolve_account(identifier)
        result = self._activate(target)
        result["killed"] = killed
        return result

    @staticmethod
    def _ensure_shared_agy_idle() -> None:
        try:
            pids = shared_agy_pids()
        except (psutil.Error, OSError, RuntimeError) as exc:
            raise AgyError("Could not check for running agy sessions. "
                           "Close shared CLI and ACP sessions before retrying.") from exc
        if pids:
            listed = ", ".join(str(pid) for pid in pids)
            raise AgyError(f"Running agy sessions may use shared credentials (PIDs: {listed}). "
                           "Close them before retrying, or use 'agyswap switch --kill' "
                           "to close them automatically, or 'agyswap run <account>' "
                           "to launch an isolated session.")

    @staticmethod
    def _close_shared_agy() -> list[int]:
        try:
            pids = shared_agy_pids()
            if not pids:
                return []
            terminate_pids(pids)
            remaining = shared_agy_pids()
        except (psutil.Error, OSError, RuntimeError) as exc:
            raise AgyError(f"Could not close running agy sessions: {exc}") from exc
        if remaining:
            listed = ", ".join(str(pid) for pid in remaining)
            raise AgyError(f"Could not close agy sessions (PIDs: {listed}). "
                           "Close them manually before retrying.")
        return pids

    def _next_enabled_account(self) -> Account:
        enabled = [
            self._seq.accounts[number]
            for number in self._seq.sequence
            if number in self._seq.accounts and not self._seq.accounts[number].disabled
        ]
        if not enabled:
            raise AgyError("No enabled accounts to switch to.")

        active_email = current_email()
        index = -1
        if active_email:
            index = next(
                (i for i, a in enumerate(enabled) if a.email.lower() == active_email.lower()),
                -1,
            )
        return enabled[(index + 1) % len(enabled)]

    def _activate(self, target: Account) -> dict:
        backup = credentials.read_token_backup(target.credential_number, target.email)
        expected = credentials.email_from_token(backup, allow_network=False)
        if expected and expected.lower() != target.email.lower():
            raise AgyError(
                f"Stored token for {target.email} actually belongs to {expected}. "
                f"Log in to {target.email} in agy and run 'agyswap add' to fix."
            )

        previous = current_email()
        live, _ = credentials.read_token()
        live_email = credentials.email_from_token(live, allow_network=False)
        profile = paths.profile_gemini_dir(target.email)
        isolated = self._matching_profile_token(target, profile)
        same_account = live_email and live_email.casefold() == target.email.casefold()
        token = max(filter(None, (live if same_account else None, isolated, backup)),
                    default=None, key=lambda item: credentials.token_expiry(item) or 0)
        if not token:
            raise AgyError(f"No stored token for {target.email}. Run 'agyswap login' first.")

        require_primary = credentials.file_only_mode() or bool(credentials.ssh_session())
        if live:
            owner = self._find_account_by_email(live_email) if live_email else None
            if owner:
                try:
                    self._save_backup_if_fresher(owner, live, required=require_primary)
                except OSError as exc:
                    raise AgyError(f"Could not preserve the current token for {owner.email}: {exc}") from exc

        try:
            written = credentials.write_token(token, require_primary=require_primary)
        except OSError as exc:
            raise AgyError(f"Could not write the primary token file: {exc}") from exc
        primary_written = str(paths.SSH_TOKEN_PATH) in written
        keyring_written = any(item.startswith("keyring:") for item in written)
        if not primary_written and (require_primary or not keyring_written):
            raise AgyError("Could not write the active token. Run 'agyswap doctor'.")
        self._record_active(target.email, active=target.email)
        return {
            "previous": previous,
            "active": target.email,
            "number": target.number,
            "targets": written,
        }

    # -- aliases ----------------------------------------------------------

    @_registry_mutation
    def alias(self, identifier: str, alias: Optional[str] = None) -> Account:
        account = self._resolve_account(identifier)
        if alias is None:
            return account
        account.alias = alias
        account.updated_at = now_iso()
        self._save_sequence()
        return account

    @_registry_mutation
    def unalias(self, identifier: str) -> Account:
        account = self._resolve_account(identifier)
        account.alias = None
        account.updated_at = now_iso()
        self._save_sequence()
        return account


__all__ = [
    "AgySwitcher",
    "AgyError",
    "AccountNotFoundError",
    "current_email",
]
