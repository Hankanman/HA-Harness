"""Where an instance's integration code comes from, and putting it there.

Three kinds of source, each installed as ``custom_components/<domain>`` in
the instance:

- **local** -- a directory, usually a checkout's ``custom_components/<domain>``.
  Linked, not copied, so edits show on the next restart without a rebuild.
- **release** -- a GitHub release of the plugin's repository: its HACS
  ``zip_release`` asset if it names one, else the release's source archive.
  ``latest`` is the newest full release, ``pre`` the newest of any kind;
  either is pinned to its tag when the instance is built, so restoring a
  snapshot brings back the same code. Downloads are cached under
  ``$XDG_CACHE_HOME/harness`` and copied into each instance.
- **ref** -- a git ref of the checkout (``ref:next``), extracted with
  ``git archive``: a branch's code without switching to it. Pinned to its
  commit when the instance is built, as a release is to its tag.

A source is kept in ``harness.json`` as ``{"kind": ..., "value": ...}`` and
reinstalled from there whenever the instance's code links are rebuilt
(``restore``, say).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from http.client import HTTPMessage
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
from typing import IO, Any, override
import urllib.error
from urllib.parse import urlsplit
import urllib.request
import zipfile

from .plugins import Plugin, PluginError

LOCAL = "local"
RELEASE = "release"
REF = "ref"

#: Release names resolved to a tag when the instance is built.
LATEST = "latest"
PRE = "pre"

_API = "https://api.github.com"
_TIMEOUT = 60.0

#: How much of a commit's hash reports show.
_SHORT = 10


@dataclass(frozen=True, slots=True)
class Source:
    """Where one integration's code comes from.

    Attributes:
        kind: ``LOCAL``, ``RELEASE`` or ``REF``.
        value: The directory, the release tag, or the git ref.
        repo: The GitHub ``owner/repo`` for a release, or the checkout a ref
            is read from.
        commit: The commit a ref was when it was resolved, which is what is
            installed. ``None`` for the other kinds, and for a ref in an
            instance built before commits were kept.
    """

    kind: str
    value: str
    repo: str | None = None
    commit: str | None = None

    def describe(self) -> str:
        """A short description, for reports."""
        if self.kind == LOCAL:
            return f"local {self.value}"
        if self.kind == RELEASE:
            return f"release {self.value} of {self.repo}"
        at = f" at {self.commit[:_SHORT]}" if self.commit else ""
        return f"git ref {self.value}{at}"

    def to_meta(self) -> dict[str, Any]:
        """The form kept in ``harness.json``."""
        return {
            "kind": self.kind,
            "value": self.value,
            "repo": self.repo,
            "commit": self.commit,
        }

    @classmethod
    def from_meta(cls, data: dict[str, Any]) -> Source:
        """Read the form kept in ``harness.json``."""
        return cls(
            kind=data["kind"],
            value=data["value"],
            repo=data.get("repo"),
            commit=data.get("commit"),
        )


@dataclass(frozen=True, slots=True)
class Checkout:
    """What a linked directory's git checkout held at one moment.

    Attributes:
        commit: The commit checked out.
        branch: The branch, or ``None`` when no branch is checked out.
        changed: Whether the integration's directory had uncommitted changes.
    """

    commit: str
    branch: str | None
    changed: bool

    def describe(self) -> str:
        """A short description, for reports."""
        where = f"{self.branch} at " if self.branch else ""
        changes = " with uncommitted changes" if self.changed else ""
        return f"{where}{self.commit[:_SHORT]}{changes}"


def cache_dir() -> Path:
    """Where downloaded releases are kept between instances."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "harness"


_GITHUB = ("github.com", "githubusercontent.com")
"""The hosts a token may follow a redirect to: GitHub's own, and no one else's.

A private repository's archive redirect carries no credentials of its own, so
codeload and the release storage still need the header. A redirect anywhere
else -- or down to plain HTTP -- does not.
"""


class _TokenStaysHome(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but keep ``$GITHUB_TOKEN`` on GitHub's own hosts.

    urllib's default handler copies every header, ``Authorization`` included,
    to wherever the redirect points. Release downloads are redirected to
    GitHub's storage, which is why the token is there at all; a redirect that
    leaves GitHub is not one we asked for.
    """

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """The redirected request, without the token once it leaves GitHub."""
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        new = urlsplit(newurl)
        host = new.hostname or ""
        if new.scheme != "https" or not any(
            host == name or host.endswith(f".{name}") for name in _GITHUB
        ):
            redirected.headers = {
                key: value
                for key, value in redirected.headers.items()
                if key.lower() != "authorization"
            }
        return redirected


_OPENER = urllib.request.build_opener(_TokenStaysHome())


def _request(url: str, *, accept: str = "application/vnd.github+json") -> bytes:
    """Fetch a URL, authenticated with ``$GITHUB_TOKEN`` when set.

    A token lifts GitHub's limit of 60 unauthenticated API calls an hour;
    nothing else needs one, for a public repository. It goes only to GitHub:
    a redirect off ``github.com``, or off HTTPS, drops it.

    Raises:
        PluginError: If the request fails.
    """
    headers = {"Accept": accept, "User-Agent": "ha-harness"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(request, timeout=_TIMEOUT) as response:
            return bytes(response.read())
    except urllib.error.HTTPError as err:
        hint = ""
        if (
            err.code in (403, 429)
            and "rate limit" in str(err.headers).lower() + str(err.reason).lower()
        ):
            hint = (
                "; GitHub limits unauthenticated calls to 60 an hour: set "
                "GITHUB_TOKEN to raise that"
            )
        elif err.code in (403, 429):
            hint = "; if GitHub is limiting calls, set GITHUB_TOKEN"
        raise PluginError(f"can't fetch {url}: {err}{hint}") from err
    except OSError as err:
        raise PluginError(f"can't fetch {url}: {err}") from err


def _json(url: str) -> Any:
    """A URL's JSON, with a clear error for anything else.

    Raises:
        PluginError: If it can't be fetched or isn't JSON (a proxy's or a
            captive portal's HTML page, say).
    """
    body = _request(url)
    try:
        return json.loads(body)
    except ValueError as err:
        raise PluginError(
            f"{url} did not answer with JSON ({err}); a proxy or captive "
            "portal may have answered instead of GitHub"
        ) from err


def _release(repo: str, name: str) -> dict[str, Any]:
    """A release's details from the GitHub API.

    Args:
        repo: ``owner/repo``.
        name: ``LATEST``, ``PRE`` or a tag.

    Raises:
        PluginError: If there is no such release.
    """
    if name == LATEST:
        return _json(f"{_API}/repos/{repo}/releases/latest")
    if name == PRE:
        releases = _json(f"{_API}/repos/{repo}/releases?per_page=20")
        published = [r for r in releases if not r.get("draft")]
        if not published:
            raise PluginError(f"{repo} has no releases")
        return published[0]
    return _json(f"{_API}/repos/{repo}/releases/tags/{name}")


def git_root(path: Path) -> Path:
    """The git checkout a directory is in.

    Raises:
        PluginError: If it isn't in one.
    """
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise PluginError(f"{path} is not in a git checkout")
    return Path(result.stdout.strip())


def _git(path: Path | str, *args: str) -> str | None:
    """What a git command that only reads prints, ``None`` if it fails.

    It takes no locks, so it can't get in the way of the user's own git, and
    doesn't start a file-system monitor the repository's config names. The
    repository's clean filters do still run: without them every Git LFS file
    would look changed, and a linked checkout is code the instance runs anyway.
    """
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    try:
        result = subprocess.run(
            [*command, "-C", str(path), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return None if result.returncode else result.stdout.strip()


def _commit_of(root: Path | str, ref: str) -> str:
    """The commit a ref names, never reading the ref as a git option.

    Raises:
        PluginError: If the checkout has no such ref.
    """
    commit = _git(
        root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"
    )
    if commit is None:
        raise PluginError(f"{root} has no git ref {ref!r}")
    return commit


def checkout(source: Source) -> Checkout | None:
    """What a linked source's checkout holds now.

    Returns:
        ``None`` if the source isn't a link, or isn't in a git checkout.
    """
    if source.kind != LOCAL:
        return None
    commit = _git(source.value, "rev-parse", "--verify", "HEAD")
    if commit is None:
        return None
    # Running the code writes __pycache__ beside it, which is no change to it.
    status = _git(
        source.value,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ".",
        ":(exclude,glob)**/__pycache__/**",
    )
    branch = _git(source.value, "symbolic-ref", "--quiet", "--short", "HEAD")
    return Checkout(commit, branch, bool(status))


def record_checkout(notes: dict[str, Any]) -> None:
    """Note in an integration's ``harness.json`` notes what its link runs now."""
    now = checkout(Source.from_meta(notes["source"]))
    notes["checkout"] = asdict(now) if now else None


def describe_installed(notes: dict[str, Any]) -> str:
    """Where an installed integration's code comes from, to the commit.

    For a link that is the checkout as it was when the instance last started
    (or was built), and what it holds now if that differs: the code a
    running instance has loaded isn't what a restart would load.

    Args:
        notes: The integration's notes from ``harness.json``.
    """
    source = Source.from_meta(notes["source"])
    text = source.describe()
    if not (kept := notes.get("checkout")):
        return text
    then = Checkout(**kept)
    text = f"{text}, {then.describe()}"
    now = checkout(source)
    if now and (now.commit, now.changed) != (then.commit, then.changed):
        text = f"{text}; the checkout is now {now.describe()}"
    return text


def stale(source: Source) -> str | None:
    """A warning if a ref is a local branch behind the one it tracks.

    It compares with the remote branch as last fetched, so it needs no
    network, and can't know of anything pushed since.

    Returns:
        The warning, or ``None`` if there is nothing to say.
    """
    if source.kind != REF or source.repo is None:
        return None
    name = _git(source.repo, "rev-parse", "--symbolic-full-name", source.value)
    if not name or not name.startswith("refs/heads/"):
        return None
    upstream = _git(
        source.repo, "for-each-ref", "--format=%(upstream:short)", "--", name
    )
    if not upstream:
        return None
    behind = _git(source.repo, "rev-list", "--count", f"{name}..{upstream}")
    if not behind or behind == "0":
        return None
    commits = "commit" if behind == "1" else "commits"
    return (
        f"the local branch {source.value} is {behind} {commits} behind {upstream} "
        f"(as last fetched); use @ref:{upstream}, or update the branch"
    )


def resolve(plugin: Plugin, text: str | None, project: Path) -> Source:
    """Turn the part of ``--with`` after ``@`` into a source.

    Without one, a checkout of the integration wins (the harness is being
    run from inside it), else its latest release.

    Args:
        plugin: The plugin being installed.
        text: ``local``, ``latest``, ``pre``, a tag, ``ref:<git ref>``, a
            directory (starting ``/``, ``.`` or ``~``), or ``None``.
        project: The directory the harness runs in.

    Returns:
        The source, a release name pinned to its tag and a ref to its commit.

    Raises:
        PluginError: If the source can't be found.
    """
    if text is None:
        text = LOCAL if plugin.local_path(project) else LATEST
    if text == LOCAL:
        path = plugin.local_path(project)
        if path is None:
            raise PluginError(
                f"no checkout of {plugin.title or plugin.name} here (looked for "
                f"custom_components/{plugin.domain}); use @latest or a path"
            )
        return Source(LOCAL, str(path.resolve()))
    if text.startswith("ref:"):
        checkout = plugin.local_path(project)
        if checkout is None:
            raise PluginError(f"@{text} needs a checkout of {plugin.name}")
        ref, root = text.removeprefix("ref:"), git_root(checkout)
        return Source(REF, ref, str(root), _commit_of(root, ref))
    # A path starts like one; a tag such as ``v1/x`` is not one.
    if text.startswith(("/", ".", "~")):
        path = Path(text).expanduser().resolve()
        if not (path / "manifest.json").is_file():
            raise PluginError(f"{path}: no manifest.json, so not an integration")
        return Source(LOCAL, str(path))
    if plugin.github is None:
        raise PluginError(f"{plugin.name} publishes no releases; use @local or a path")
    tag = str(_release(plugin.github, text)["tag_name"])
    return Source(RELEASE, tag, plugin.github)


def _integration_root(names: list[str], domain: str) -> str | None:
    """The archive folder holding the integration's ``manifest.json``.

    A HACS ``zip_release`` holds the integration's files at its root; a
    source archive holds ``<top>/custom_components/<domain>/``.

    Returns:
        The folder's prefix (``""`` for the root), or ``None``.
    """
    for name in sorted(names, key=len):
        path = PurePosixPath(name)
        if path.name != "manifest.json":
            continue
        parent = path.parent
        if parent == PurePosixPath("."):
            return ""
        if parent.parts[-2:] == ("custom_components", domain):
            return f"{parent}/"
    return None


def _extract(archive: bytes, domain: str, target: Path) -> None:
    """Unpack an integration from a release archive into ``target``.

    Raises:
        PluginError: If the archive holds no integration.
    """
    try:
        bundle_file = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as err:
        raise PluginError(
            f"the release archive for {domain} is not a zip file ({err}); "
            "a proxy or captive portal may have answered instead of GitHub"
        ) from err
    with bundle_file as bundle:
        root = _integration_root(bundle.namelist(), domain)
        if root is None:
            raise PluginError(f"the release archive holds no {domain} integration")
        staging = target.with_name(target.name + ".partial")
        shutil.rmtree(staging, ignore_errors=True)
        for member in bundle.infolist():
            if member.is_dir() or not member.filename.startswith(root):
                continue
            relative = PurePosixPath(member.filename[len(root) :])
            if relative.is_absolute() or ".." in relative.parts:
                raise PluginError(
                    f"unsafe path in the release archive: {member.filename}"
                )
            destination = staging.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(bundle.read(member))
        shutil.rmtree(target, ignore_errors=True)
        staging.rename(target)


def download_release(source: Source, domain: str, asset: str | None) -> Path:
    """The integration from a release, downloaded once and cached.

    Args:
        source: A release source.
        domain: The integration's domain.
        asset: The release asset holding it, or ``None`` for the source
            archive.

    Returns:
        The cached copy of ``custom_components/<domain>``.
    """
    assert source.repo is not None
    cached = cache_dir() / "releases" / source.repo.replace("/", "__") / source.value
    code = cached / domain
    if (code / "manifest.json").is_file():
        return code
    release = _release(source.repo, source.value)
    url = next(
        (
            item["browser_download_url"]
            for item in release.get("assets", [])
            if asset is not None and item.get("name") == asset
        ),
        None,
    )
    accept = "application/octet-stream"
    if url is None:
        # The source archive comes from the API, which refuses anything but
        # its own media type; an asset is a plain file and takes any.
        archive = release.get("zipball_url")
        if not archive:
            raise PluginError(
                f"release {source.value} of {source.repo} has nothing to download"
            )
        url, accept = archive, "application/vnd.github+json"
    cached.mkdir(parents=True, exist_ok=True)
    _extract(_request(url, accept=accept), domain, code)
    return code


def remove(link: Path) -> None:
    """Remove whatever is at ``link``: a link, a file or a directory."""
    if link.is_symlink() or link.is_file():
        link.unlink()
    elif link.exists():
        shutil.rmtree(link)


def install(source: Source, domain: str, config_dir: Path, asset: str | None) -> str:
    """Put an integration's code into an instance.

    Args:
        source: Where the code comes from.
        domain: The integration's domain.
        config_dir: The instance directory.
        asset: The release asset, for a release source.

    Returns:
        The installed code's manifest version.

    Raises:
        PluginError: If the code can't be installed.
    """
    custom = config_dir / "custom_components"
    custom.mkdir(exist_ok=True)
    target = custom / domain
    remove(target)
    if source.kind == LOCAL:
        target.symlink_to(Path(source.value), target_is_directory=True)
    elif source.kind == RELEASE:
        shutil.copytree(download_release(source, domain, asset), target)
    elif source.kind == REF:
        assert source.repo is not None
        archive = subprocess.run(
            [
                "git",
                "-C",
                source.repo,
                "archive",
                # Out of harness.json, which a snapshot may have brought from
                # elsewhere: only ever a hash git itself gave.
                _commit_of(source.repo, source.commit or source.value),
                f"custom_components/{domain}",
            ],
            capture_output=True,
            check=False,
        )
        if archive.returncode:
            raise PluginError(
                f"can't extract {source.describe()} from {source.repo}: "
                f"{archive.stderr.decode().strip()}"
            )
        subprocess.run(
            ["tar", "-x", "-C", str(config_dir)], input=archive.stdout, check=True
        )
    else:
        raise PluginError(f"unknown source kind {source.kind!r}")
    return manifest_version(target)


def manifest_version(code_dir: Path) -> str:
    """The ``version`` in an integration's manifest, ``?`` if it has none."""
    try:
        manifest = json.loads((code_dir / "manifest.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        return "?"
    return str(manifest.get("version", "?"))
