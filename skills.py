#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sys

# ── Path safety ────────────────────────────────────────────────────
# Guard against path traversal and invalid skill names.

# Characters disallowed in skill names (will be replaced with '-')
_SANITIZE_RE = re.compile(r'[^a-zA-Z0-9_.-]')


def sanitize_name(name: str) -> str:
    """Replace unsafe characters in a skill/agent name with '-'.

    Prevents path traversal via ``../``, control characters, and
    other special chars that could escape the intended directory.
    """
    return _SANITIZE_RE.sub('-', name)


def _normalize_path(path: Path) -> Path:
    """Drop the Windows extended-length prefix so equal paths compare equal.

    Resolving a junction goes through ``GetFinalPathNameByHandle``, which hands
    back the ``\\\\?\\C:\\...`` form. Left alone, that string never equals the
    plain ``C:\\...`` path to the same directory, so every junction reads as
    "points elsewhere".
    """
    if os.name != "nt":
        return path
    text = str(path)
    if text.startswith("\\\\?\\"):
        text = text[4:]
        if text[:4].upper() == "UNC\\":
            text = "\\\\" + text[4:]
        return Path(text)
    return path


def same_path(first: Path, second: Path) -> bool:
    """True if both paths point at the same filesystem object."""
    try:
        return os.path.samefile(first, second)
    except OSError:
        return os.path.normcase(str(first)) == os.path.normcase(str(second))


def is_safe_path(target: Path, base: Path) -> bool:
    """Return True if *target* resolves to a path under *base*.

    This prevents symlink/copy operations from escaping the intended
    parent directory via ``../`` or absolute-path trickery.

    The containment check uses ``is_relative_to`` instead of string prefixing:
    on Windows the separator is ``\\``, so comparing against ``base + "/"``
    rejected every legitimate child path and made the whole guard fail closed.
    """
    try:
        resolved = _normalize_path(target.resolve())
        base_resolved = _normalize_path(base.resolve())
        # Strictly below *base*: base itself is not a valid target.
        if same_path(resolved, base_resolved):
            return False
        return resolved.is_relative_to(base_resolved)
    except (OSError, ValueError):
        return False


def is_safe_skill_dir(candidate: Path) -> bool:
    """Return True if *candidate* is a safe name under the repo root.

    Also verifies the candidate is a directory (not a link pointing
    somewhere outside the repo).
    """
    if not candidate.is_dir():
        return False
    if candidate.is_symlink() or _is_junction(candidate):
        try:
            return candidate.resolve().is_relative_to(candidate.parent.resolve())
        except (OSError, ValueError):
            return False
    return True


# ── Terminal colors ───────────────────────────────────────────────


def _enable_windows_ansi() -> bool:
    """Enable VT escape processing on the Windows console.

    cmd.exe renders ANSI colour only when the console mode carries
    ENABLE_VIRTUAL_TERMINAL_PROCESSING; otherwise the codes print as literal
    ``←[2m`` noise. Returns False when the mode cannot be set (redirected
    output, legacy console), so the caller falls back to plain text.
    """
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # stdout
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


try:
    _IS_TTY = sys.stdout.isatty()
except (OSError, AttributeError):
    _IS_TTY = False

if _IS_TTY and not _enable_windows_ansi():
    _IS_TTY = False

if _IS_TTY:
    DIM = '\x1b[2m'
    BOLD = '\x1b[1m'
    RESET = '\x1b[0m'
    OK = '\x1b[1;32m'    # bold green
    WARN = '\x1b[1;33m'  # bold yellow
    ERR = '\x1b[1;31m'   # bold red
    INFO = '\x1b[1;36m'  # bold cyan
else:
    DIM = BOLD = RESET = OK = WARN = ERR = INFO = ''


def _dsh_skills_dir() -> str:
    """DeepSeek Harness (CLI: ``dsh``) user-scope skills dir.

    dsh resolves user skills from ``$DSH_HOME/skills`` and defaults DSH_HOME to
    ``~/.dsh``. Read the env var rather than hardcoding ``~`` so a relocated
    DSH_HOME still resolves to the directory dsh actually scans.
    """
    return os.path.join(os.environ.get("DSH_HOME") or "~/.dsh", "skills")


AGENTS = {
    "codex": "~/.codex/skills",
    "claude-code": "~/.claude/skills",
    "opencode": "~/.config/opencode/skills",
    "kimi": "~/.kimi/skills",
    "hermes": "~/.hermes/skills",
    "minimax": "~/.minimax/skills",
    "dsh": _dsh_skills_dir(),
}

MANIFEST = "skills.manifest.json"


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path


@dataclass(frozen=True)
class LinkStatus:
    state: str
    target: Path | None = None
    message: str = ""


def repo_root(start: Path | None = None) -> Path:
    return (start or Path.cwd()).resolve()


def discover_skills(root: Path) -> list[Skill]:
    result: list[Skill] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if (child / "SKILL.md").is_file():
            result.append(Skill(child.name, child.resolve()))
    return result


def _is_junction(path: Path) -> bool:
    """True if *path* is a Windows directory junction.

    Junctions are reparse points, but ``Path.is_symlink()`` reports False for
    them — so without this check a junction looks like a real directory and
    install/uninstall both refuse to touch it ("target is not a link").
    """
    if os.name != "nt":
        return False
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction is not None:
        try:
            return isjunction(path)
        except OSError:
            return False
    try:
        st = path.lstat()
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(st, "st_file_attributes", 0) & reparse) and stat.S_ISDIR(st.st_mode)


def link_target(link_path: Path) -> Path | None:
    """Return what *link_path* points at, or None if it is not a link at all."""
    if link_path.is_symlink():
        raw = Path(os.readlink(link_path))
        return raw if raw.is_absolute() else (link_path.parent / raw)
    if _is_junction(link_path):
        return link_path.resolve()
    return None


def _create_junction(target: Path, link_path: Path) -> bool:
    """Create a directory junction. Returns False if every strategy failed."""
    try:
        # CPython ships this helper on Windows; avoids spawning a console window
        # the way `cmd /c mklink` does. Not in the stubs, hence getattr.
        import _winapi

        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is not None:
            create_junction(str(target), str(link_path))
            return True
    except Exception:
        pass
    try:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            check=True,
            capture_output=True,
        )
        return True
    except Exception:
        return False


def create_link(target: Path, link_path: Path) -> str:
    """Link *link_path* to *target*; return the kind of link created.

    ``"symlink"`` on POSIX (and on Windows with Developer Mode / elevation).
    ``"junction"`` when Windows refuses the symlink: creating one requires
    SeCreateSymbolicLinkPrivilege, so a plain user shell gets WinError 1314.
    A junction needs no privilege and is transparent to anything walking the
    directory, so agents load the skills either way.
    """
    try:
        os.symlink(target, link_path, target_is_directory=True)
        return "symlink"
    except OSError:
        if os.name != "nt" or not _create_junction(target, link_path):
            raise
        return "junction"


def remove_link(link_path: Path) -> None:
    """Remove a link without touching its target.

    A junction is a directory, so ``unlink()`` raises ``PermissionError``;
    ``rmdir()`` detaches it and leaves the real skill directory intact.
    """
    if _is_junction(link_path):
        os.rmdir(link_path)
    else:
        link_path.unlink()


def link_status(local_skill: Path, link_path: Path) -> LinkStatus:
    local_skill = _normalize_path(local_skill.resolve())
    try:
        path_exists = link_path.exists()
    except PermissionError:
        path_exists = False
    target = link_target(link_path)
    if target is None:
        if not path_exists:
            return LinkStatus("missing")
        return LinkStatus("conflict", _normalize_path(link_path.resolve()), "target is not a link")
    try:
        target_exists = target.exists()
    except PermissionError:
        target_exists = False
    if not target_exists:
        return LinkStatus("broken", _normalize_path(target), "link target does not exist")
    resolved = _normalize_path(target.resolve())
    if same_path(resolved, local_skill):
        return LinkStatus("linked", resolved)
    return LinkStatus("conflict", resolved, "link points elsewhere")


def agent_dirs(overrides: dict[str, str] | None = None) -> dict[str, Path]:
    values = dict(AGENTS)
    if overrides:
        values.update(overrides)
    return {name: Path(os.path.expanduser(path)).resolve() for name, path in values.items()}


def parse_agent_overrides(values: list[str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"error: invalid --agent-dir value {value!r}; expected name=path")
        name, path = value.split("=", 1)
        if not name or not path:
            raise SystemExit(f"error: invalid --agent-dir value {value!r}; expected name=path")
        result[name] = path
    return result


def select_agents(name: str | None, registry: dict[str, Path]) -> dict[str, Path]:
    if name in (None, "all"):
        return registry
    if name not in registry:
        raise SystemExit(f"error: unknown agent {name}")
    return {name: registry[name]}


def select_skills(name: str | None, root: Path) -> list[Skill]:
    skills = discover_skills(root)
    if name is None:
        return skills
    selected = [skill for skill in skills if skill.name == name]
    if not selected:
        raise SystemExit(f"error: unknown skill {name}")
    return selected


def print_status(root: Path, registry: dict[str, Path], agent: str | None, skill_name: str | None) -> int:
    selected_agents = select_agents(agent, registry)
    selected_skills = select_skills(skill_name, root)
    print("Skill\tAgent\tState\tTarget")
    for skill in selected_skills:
        for agent_name, agent_dir in selected_agents.items():
            path = agent_dir / skill.name
            status = link_status(skill.path, path)
            target = str(status.target) if status.target else "-"
            print(f"{skill.name}\t{agent_name}\t{status.state}\t{target}")
    return 0


def install(root: Path, registry: dict[str, Path], agent: str | None, skill_name: str | None) -> int:
    selected_agents = select_agents(agent, registry)
    selected_skills = select_skills(skill_name, root)
    failed = False
    for skill in selected_skills:
        for agent_name, agent_dir in selected_agents.items():
            agent_dir.mkdir(parents=True, exist_ok=True)
            link_path = agent_dir / skill.name
            status = link_status(skill.path, link_path)
            if status.state == "linked":
                print(f"{skill.name}\t{agent_name}\tlinked")
                continue
            if status.state != "missing":
                failed = True
                reason = f" ({status.message})" if status.message else ""
                print(f"error: {agent_name}/{skill.name} is {status.state}{reason}; expected missing or linked")
                print(f"  inspect: ls -ld {link_path}")
                print(f"  fix: rm -rf {link_path} && ./skills install --agent {agent_name} --skill {skill.name}")
                continue
            kind = create_link(skill.path, link_path)
            suffix = "" if kind == "symlink" else f" ({kind})"
            print(f"{skill.name}\t{agent_name}\tinstalled{suffix}")
    return 1 if failed else 0


def uninstall(root: Path, registry: dict[str, Path], agent: str | None, skill_name: str | None) -> int:
    selected_agents = select_agents(agent, registry)
    selected_skills = select_skills(skill_name, root)
    failed = False
    for skill in selected_skills:
        for agent_name, agent_dir in selected_agents.items():
            link_path = agent_dir / skill.name
            status = link_status(skill.path, link_path)
            if status.state == "missing":
                print(f"{skill.name}\t{agent_name}\tmissing")
                continue
            if status.state != "linked":
                failed = True
                reason = f" ({status.message})" if status.message else ""
                print(f"error: {agent_name}/{skill.name} is {status.state}{reason}; refusing to remove")
                continue
            remove_link(link_path)
            print(f"{skill.name}\t{agent_name}\tuninstalled")
    return 1 if failed else 0


def _grouped_install_report(
    title: str, subtitle: str, rows: list[tuple[str, str, LinkStatus]]
) -> None:
    """Print a human-readable installed / not-installed / problematic report.

    *rows* is a list of ``(item_name, location, LinkStatus)`` tuples —
    *item_name* is the skill name (agent view) or agent name (skill view),
    and *location* is the agent dir or skill path shown as a subtitle.
    """
    installed = [(n, loc, s) for n, loc, s in rows if s.state == "linked"]
    missing = [(n, loc, s) for n, loc, s in rows if s.state == "missing"]
    other = [(n, loc, s) for n, loc, s in rows if s.state not in ("linked", "missing")]

    print(f"{BOLD}{title}{RESET}  {DIM}{subtitle}{RESET}")
    print()

    print(f"{BOLD}Installed ({len(installed)}):{RESET}")
    if installed:
        for name, _loc, _s in sorted(installed):
            print(f"  {OK}✓{RESET} {name}")
    else:
        print(f"  {DIM}(none){RESET}")
    print()

    print(f"{BOLD}Not installed ({len(missing)}):{RESET}")
    if missing:
        for name, _loc, _s in sorted(missing):
            print(f"  {ERR}✗{RESET} {name}")
    else:
        print(f"  {DIM}(none){RESET}")

    if other:
        print()
        print(f"{BOLD}Problematic ({len(other)}):{RESET}")
        for name, _loc, s in sorted(other):
            detail = s.message or s.state
            print(f"  {WARN}!{RESET} {name}  {DIM}({s.state}: {detail}){RESET}")


def list_for_agent(root: Path, registry: dict[str, Path], agent: str) -> int:
    """Show which local skills are installed (or not) for a specific agent."""
    if agent not in registry:
        raise SystemExit(f"error: unknown agent {agent!r}; known: {', '.join(sorted(registry))}")
    agent_dir = registry[agent]
    rows: list[tuple[str, str, LinkStatus]] = []
    for skill in discover_skills(root):
        rows.append((skill.name, str(agent_dir), link_status(skill.path, agent_dir / skill.name)))
    _grouped_install_report(f"Agent: {agent}", str(agent_dir), rows)
    return 0


def list_for_skill(root: Path, registry: dict[str, Path], skill_name: str) -> int:
    """Show which agents have a specific skill installed (or not)."""
    skills = [s for s in discover_skills(root) if s.name == skill_name]
    if not skills:
        raise SystemExit(f"error: unknown skill {skill_name!r}")
    skill = skills[0]
    rows: list[tuple[str, str, LinkStatus]] = []
    for agent_name, agent_dir in registry.items():
        rows.append((agent_name, str(agent_dir), link_status(skill.path, agent_dir / skill.name)))
    _grouped_install_report(f"Skill: {skill_name}", str(skill.path), rows)
    return 0


def cmd_list(
    root: Path, registry: dict[str, Path], agent: str | None, skill_name: str | None
) -> int:
    """List local skills, or query install status by agent / by skill.

    - No flags: print local skill names (one per line).
    - ``--agent NAME``: show which skills are installed vs. not for that agent.
    - ``--skill NAME``: show which agents have that skill installed vs. not.
    """
    if agent is None and skill_name is None:
        for skill in discover_skills(root):
            print(skill.name)
        return 0
    if agent is not None:
        return list_for_agent(root, registry, agent)
    return list_for_skill(root, registry, skill_name)


def manifest_path(root: Path) -> Path:
    return root / MANIFEST


def load_manifest(root: Path) -> dict[str, Any]:
    path = manifest_path(root)
    if not path.exists():
        return {"skills": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if "skills" not in data or not isinstance(data["skills"], dict):
        raise SystemExit(f"error: invalid manifest {path}: missing object field 'skills'")
    return data


def save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    path = manifest_path(root)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True, capture_output=True)


def source_cache_dir(root: Path, repo: str) -> Path:
    digest = hashlib.sha1(repo.encode("utf-8")).hexdigest()[:16]
    return root / ".cache" / "sources" / digest


# Track last fetch time per cache dir to avoid redundant fetches
_fetch_timestamps: dict[str, float] = {}
_FETCH_INTERVAL = 300  # seconds (5 min)


def ensure_source_repo(root: Path, source: dict[str, Any]) -> Path:
    repo = source["repo"]
    cache = source_cache_dir(root, repo)
    if cache.exists():
        # Skip fetch if recently done
        cache_key = str(cache)
        now = time.time()
        if cache_key not in _fetch_timestamps or (now - _fetch_timestamps[cache_key]) > _FETCH_INTERVAL:
            run_git(cache, "fetch", "--all", "--prune")
            _fetch_timestamps[cache_key] = now
        return cache
    cache.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--filter=blob:none", "--no-checkout", repo, str(cache)],
        check=True,
        text=True,
        capture_output=True,
    )
    return cache


def _resolve_ref(ref: str, repo_dir: Path | None = None) -> str:
    """fetch 只更新 origin/<ref>，本地 ref 停在旧 commit；用 origin/<ref> 拿最新。

    完整 40 位 sha 或已带 origin//refs/ 前缀的 ref 原样返回。
    若 repo_dir 存在但 origin/<ref> 不存在（本地 init 的 repo 没有 origin），回退原 ref。
    """
    if ref and not ref.startswith(("origin/", "refs/")) and not re.fullmatch(r"[0-9a-f]{40}", ref):
        candidate = f"origin/{ref}"
        if repo_dir is not None:
            probe = subprocess.run(["git", "rev-parse", "--verify", "--quiet", candidate],
                                   cwd=repo_dir, text=True, capture_output=True)
            if probe.returncode != 0:
                return ref
        return candidate
    return ref


def latest_path_commit(repo_dir: Path, ref: str, source_path: str) -> str:
    result = run_git(repo_dir, "log", "-1", "--format=%H", _resolve_ref(ref, repo_dir), "--", source_path)
    commit = result.stdout.strip()
    if not commit:
        raise FileNotFoundError(source_path)
    return commit


def source_entry(manifest: dict[str, Any], skill_name: str) -> dict[str, Any] | None:
    entry = manifest.get("skills", {}).get(skill_name)
    if not entry:
        return None
    return entry.get("source")



def parse_github_shorthand(ref: str) -> dict[str, str] | None:
    """Parse ``owner/repo`` or ``owner/repo/path/to/skill`` into source config.

    Returns ``None`` if the string isn't a GitHub shorthand.
    """
    m = re.match(r'^([\w.-]+)/([\w.-]+)(/.*)?$', ref)
    if not m:
        return None
    owner, repo, subpath = m.group(1), m.group(2), (m.group(3) or '').strip('/')
    return {
        'type': 'git',
        'repo': f'https://github.com/{owner}/{repo}.git',
        'path': f'skills/{subpath}' if subpath else 'skills',
        'ref': 'main',
        'last_commit': '',
        'last_checked_at': '',
    }


def cmd_add(root: Path, source_ref: str, agents: list[str] | None) -> int:
    """Clone a remote skills source and install all matching skills.

    *source_ref* can be a GitHub shorthand (``owner/repo``,
    ``owner/repo/path``) or a full git URL.
    """
    # Parse the source reference
    source = parse_github_shorthand(source_ref)
    if source is None:
        # Treat as full git URL — assume skills are at root
        source = {
            'type': 'git',
            'repo': source_ref,
            'path': '.',
            'ref': 'main',
            'last_commit': '',
            'last_checked_at': '',
        }

    # Resolve root for this source
    add_root = root / '.cache' / 'staging'
    add_root.mkdir(parents=True, exist_ok=True)

    print(f'  {OK} Cloning {source["repo"]} ...', flush=True)
    try:
        repo_dir = ensure_source_repo(root, source)
        # Checkout the relevant path
        checkout_path = repo_dir / source['path']
        if not checkout_path.exists():
            run_git(repo_dir, 'checkout', source['ref'], '--', source['path'])
        if not checkout_path.exists():
            print(f'  {ERR} Path "{source["path"]}" not found in {source["repo"]}')
            return 1
    except subprocess.CalledProcessError as e:
        print(f'  {ERR} Clone failed: {e.stderr.strip()}')
        return 1

    # Discover skills in the checked-out path
    discovered = discover_skills(checkout_path)
    if not discovered:
        print(f'  {WARN} No skills (SKILL.md) found in {source["repo"]}/{source["path"]}')
        return 0

    # Load manifest for tracking
    manifest = load_manifest(root)

    # Install each skill: copy to repo root + symlink to agents
    installed = []
    registry = agent_dirs()
    # Filter agents if specified
    selected_registry: dict[str, Path] = {}
    for name, path in registry.items():
        if agents is None or name in agents:
            selected_registry[name] = path

    for skill in discovered:
        safe_name = sanitize_name(skill.name)
        dest = root / safe_name

        # Copy skill to local repo root (idempotent — skip if already exists with same content)
        if not dest.exists() or (dest / 'SKILL.md').stat().st_mtime < (skill.path / 'SKILL.md').stat().st_mtime:
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(skill.path, dest, symlinks=True)
            print(f'  {OK} Copied skill "{safe_name}"', flush=True)
        else:
            print(f'  {DIM}Skill "{safe_name}" already exists, skipping copy{RESET}')

        # Add/update manifest entry
        skill_entry = manifest['skills'].setdefault(safe_name, {})
        if 'description' not in skill_entry:
            skill_entry['description'] = ''
        skill_entry['source'] = source.copy()
        commit = 'unknown'
        try:
            commit = run_git(repo_dir, 'log', '-1', '--format=%H', '--', source['path']).stdout.strip()
        except subprocess.CalledProcessError:
            pass
        skill_entry['source']['last_commit'] = commit
        skill_entry['source']['last_checked_at'] = (
            datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
        )

        # Symlink to agents
        for agent_name, agent_dir in selected_registry.items():
            safe_agent_name = sanitize_name(agent_name)
            agent_dir.mkdir(parents=True, exist_ok=True)
            link_target = agent_dir / safe_name
            try:
                link_exists = link_target.exists()
            except PermissionError:
                link_exists = False
            try:
                is_link = link_target.is_symlink()
            except PermissionError:
                is_link = False
            if link_exists or is_link:
                try:
                    if is_link and link_target.resolve() == dest.resolve():
                        continue  # already points here
                except PermissionError:
                    pass
                link_target.unlink()
            try:
                os.symlink(dest, link_target)
                installed.append(f'{safe_name} → {safe_agent_name}')
            except OSError as e:
                print(f'  {ERR} Symlink failed: {e}')

    save_manifest(root, manifest)
    print('')
    if installed:
        print(f'  {OK} Installed {len(installed)} skill(s)')
        for item in installed:
            print(f'      {DIM}{item}{RESET}')
    else:
        print(f'  {INFO} Nothing new to install')
    return 0


def source_status(root: Path, skill_name: str) -> dict[str, str]:
    manifest = load_manifest(root)
    source = source_entry(manifest, skill_name)
    if not source or source.get("type") == "local":
        return {"skill": skill_name, "status": "local-only", "local": "", "upstream": ""}
    try:
        repo_dir = ensure_source_repo(root, source)
        upstream = latest_path_commit(repo_dir, source.get("ref", "main"), source["path"])
    except FileNotFoundError:
        return {"skill": skill_name, "status": "source-missing", "local": source.get("last_commit", ""), "upstream": ""}
    except (subprocess.CalledProcessError, OSError):
        return {"skill": skill_name, "status": "source-invalid", "local": source.get("last_commit", ""), "upstream": ""}
    local = source.get("last_commit", "")
    status = "current" if local == upstream else "update-available"
    return {"skill": skill_name, "status": status, "local": local, "upstream": upstream}


def prefetch_source_repos(root: Path, skill_names: list[str]) -> None:
    """Fetch each unique source repo at most once.

    Iterating skills one-by-one would call ``git fetch`` per skill; for a
    manifest where many skills share one upstream repo that hammers the
    remote and triggers rate limits. Group by repo URL and fetch once each.
    """
    manifest = load_manifest(root)
    seen: set[str] = set()
    for name in skill_names:
        source = source_entry(manifest, name)
        if not source or source.get("type") == "local":
            continue
        repo = source.get("repo", "")
        if not repo or repo in seen:
            continue
        seen.add(repo)
        try:
            ensure_source_repo(root, source)
        except (subprocess.CalledProcessError, OSError):
            # Defer error reporting to the per-skill path
            pass


def outdated(root: Path, skill_name: str | None) -> int:
    manifest = load_manifest(root)
    names = [skill_name] if skill_name else sorted({skill.name for skill in discover_skills(root)} | set(manifest["skills"]))
    prefetch_source_repos(root, names)
    print("Skill\tLocal Commit\tUpstream Commit\tStatus")
    failed = False
    for name in names:
        status = source_status(root, name)
        if status["status"] in {"source-missing", "source-invalid"}:
            failed = True
        print(f"{name}\t{status['local'] or '-'}\t{status['upstream'] or '-'}\t{status['status']}")
    return 1 if failed else 0


def is_dirty_path(root: Path, path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "--", str(path.relative_to(root))],
            cwd=root,
            check=True,
            text=True,
            capture_output=True,
        )
    except (ValueError, subprocess.CalledProcessError):
        return False
    return bool(result.stdout.strip())


def copy_source_path(repo_dir: Path, ref: str, source_path: str, destination: Path) -> None:
    source_dir = repo_dir / source_path
    # Clean previous checkout contents (preserve .git).
    # Never rmtree source_dir itself — if source_path is ".", that IS the cache
    # root and rmtree would wipe the entire bare repo.
    if source_dir.exists():
        for item in source_dir.iterdir():
            if item.name == ".git":
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    run_git(repo_dir, "checkout", _resolve_ref(ref, repo_dir), "--", source_path)
    if not (source_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"{source_path}/SKILL.md")
    # Atomic replace: copy into temp dir first, then move into place so a
    # mid-copy failure leaves the existing destination intact.
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "skill"
        shutil.copytree(source_dir, staging)
        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(staging), str(destination))


def sync_skill(root: Path, skill_name: str) -> int:
    manifest = load_manifest(root)
    source = source_entry(manifest, skill_name)
    if not source:
        print(f"error: {skill_name} has no source entry")
        return 1
    if source.get("type") == "local":
        print(f"{skill_name}\tskipped\tlocal-source")
        return 0
    destination = root / skill_name
    if is_dirty_path(root, destination):
        print(f"error: {skill_name} is dirty-local; commit or stash changes before sync")
        return 1
    try:
        repo_dir = ensure_source_repo(root, source)
        upstream = latest_path_commit(repo_dir, source.get("ref", "main"), source["path"])
        copy_source_path(repo_dir, source.get("ref", "main"), source["path"], destination)
    except FileNotFoundError as exc:
        print(f"error: source-missing: {exc}")
        return 1
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"error: source-invalid: {exc}")
        return 1
    source["last_commit"] = upstream
    source["last_checked_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    save_manifest(root, manifest)
    print(f"{skill_name}\tsynced\t{upstream}")
    return 0


def read_frontmatter_name(skill_md: Path) -> str | None:
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return None


def doctor(root: Path) -> int:
    failed = False
    skills_found = discover_skills(root)
    local_names = {skill.name for skill in skills_found}
    frontmatter_names: dict[str, list[str]] = {}

    for skill in skills_found:
        skill_md = skill.path / "SKILL.md"
        if not skill_md.is_file():
            failed = True
            print(f"[error] {skill.name} missing SKILL.md")
            continue
        print(f"[ok] {skill.name} has SKILL.md")

        frontmatter_name = read_frontmatter_name(skill_md)
        if not frontmatter_name:
            failed = True
            print(f"[error] {skill.name} missing frontmatter name")
            continue

        frontmatter_names.setdefault(frontmatter_name, []).append(skill.name)
        if frontmatter_name == skill.name:
            print(f"[ok] {skill.name} frontmatter name matches")
        else:
            # A directory alias: skills collected from upstream repositories keep
            # their upstream directory name (often prefixed, such as `ua-`, to
            # avoid clashes) while SKILL.md carries the canonical skill name.
            # Agent loaders read the frontmatter name, so a mismatch alone is
            # informational; only duplicate names break installation.
            print(f"[warn] {skill.name} frontmatter name is {frontmatter_name} (directory alias)")

    for frontmatter_name, dir_names in sorted(frontmatter_names.items()):
        if len(dir_names) > 1:
            failed = True
            joined = ", ".join(sorted(dir_names))
            print(f"[error] duplicate frontmatter name {frontmatter_name} in: {joined}")

    manifest = load_manifest(root)
    for name in sorted(manifest["skills"]):
        if name not in local_names:
            failed = True
            print(f"[error] manifest references missing local skill: {name}")
        else:
            print(f"[ok] manifest references local skill: {name}")
    return 1 if failed else 0


def sources_list(root: Path) -> int:
    manifest = load_manifest(root)
    print("Skill\tType\tRepo\tRef\tPath\tLast Commit\tDescription")
    for name in sorted(manifest["skills"]):
        entry = manifest["skills"][name]
        source = entry.get("source", {})
        print(
            f"{name}\t{source.get('type', '-')}\t{source.get('repo', '-')}\t{source.get('ref', '-')}"
            f"\t{source.get('path', '-')}\t{source.get('last_commit', '-')}\t{entry.get('description', '-')}"
        )
    return 0


def sources_add(root: Path, skill_name: str, repo: str, source_path: str, ref: str) -> int:
    select_skills(skill_name, root)
    manifest = load_manifest(root)
    entry = manifest["skills"].setdefault(skill_name, {})
    entry["source"] = {
        "type": "git",
        "repo": repo,
        "ref": ref,
        "path": source_path,
        "last_commit": "",
        "last_checked_at": "",
    }
    save_manifest(root, manifest)
    print(f"{skill_name}\tsource-added")
    return 0


def sources_remove(root: Path, skill_name: str) -> int:
    manifest = load_manifest(root)
    manifest["skills"].pop(skill_name, None)
    save_manifest(root, manifest)
    print(f"{skill_name}\tsource-removed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="skills", description="Manage repository agent skills")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    parser.add_argument("--agent-dir", action="append", default=[], help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    list_parser = sub.add_parser("list", help="List local skills and agent install status")
    list_group = list_parser.add_mutually_exclusive_group()
    list_group.add_argument(
        "--agent",
        default=None,
        help="Show which skills are installed vs. not for a specific agent",
    )
    list_group.add_argument(
        "--skill",
        default=None,
        help="Show which agents have a specific skill installed vs. not",
    )
    add_parser = sub.add_parser("add", help="Install skills from a remote source")
    add_parser.add_argument("source", help="GitHub shorthand (owner/repo[/path]) or git URL")
    add_parser.add_argument("--agent", action="append", default=[], help="Only install for specific agent(s)")
    status_parser = sub.add_parser("status", help="Show local install status")
    status_parser.add_argument("--agent", default=None)
    status_parser.add_argument("--skill", default=None)
    install_parser = sub.add_parser("install", help="Install skills as symlinks")
    install_parser.add_argument("--agent", default="all")
    install_parser.add_argument("--skill", default=None)
    uninstall_parser = sub.add_parser("uninstall", help="Remove skill symlinks")
    uninstall_parser.add_argument("--agent", default="all")
    uninstall_parser.add_argument("--skill", default=None)
    sub.add_parser("doctor", help="Validate local skills and manifest")
    outdated_parser = sub.add_parser("outdated", help="Check upstream source updates")
    outdated_parser.add_argument("skill", nargs="?")
    sync_parser = sub.add_parser("sync", help="Sync upstream source updates")
    sync_parser.add_argument("skill", nargs="?")
    sync_parser.add_argument("--all", action="store_true")
    sources = sub.add_parser("sources", help="Manage source manifest")
    sources_sub = sources.add_subparsers(dest="sources_command", required=True)
    sources_sub.add_parser("list", help="List source entries")
    sources_add_parser = sources_sub.add_parser("add", help="Add or update source entry")
    sources_add_parser.add_argument("skill")
    sources_add_parser.add_argument("--repo", required=True)
    sources_add_parser.add_argument("--path", required=True)
    sources_add_parser.add_argument("--ref", default="main")
    sources_remove_parser = sources_sub.add_parser("remove", help="Remove source entry")
    sources_remove_parser.add_argument("skill")

    args = parser.parse_args(argv)
    root = repo_root(args.root)
    registry = agent_dirs(parse_agent_overrides(args.agent_dir))
    if args.command == "list":
        return cmd_list(root, registry, args.agent, args.skill)
    if args.command == "add":
        return cmd_add(root, args.source, args.agent or None)
    if args.command == "status":
        return print_status(root, registry, args.agent, args.skill)
    if args.command == "install":
        return install(root, registry, args.agent, args.skill)
    if args.command == "uninstall":
        return uninstall(root, registry, args.agent, args.skill)
    if args.command == "sources":
        if args.sources_command == "list":
            return sources_list(root)
        if args.sources_command == "add":
            return sources_add(root, args.skill, args.repo, args.path, args.ref)
        if args.sources_command == "remove":
            return sources_remove(root, args.skill)
    if args.command == "outdated":
        return outdated(root, args.skill)
    if args.command == "sync":
        if args.all:
            manifest = load_manifest(root)
            names = sorted(manifest["skills"])
            prefetch_source_repos(root, names)
            failed = False
            for name in names:
                failed = sync_skill(root, name) != 0 or failed
            return 1 if failed else 0
        if not args.skill:
            parser.error("sync requires a skill or --all")
        return sync_skill(root, args.skill)
    if args.command == "doctor":
        return doctor(root)
    parser.error(f"command not implemented yet: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
