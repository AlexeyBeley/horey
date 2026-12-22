"""
Where a product's snapshots and comparisons live: by default <system temp>/horey_mcp/<product>/snapshots (the product's
StorageSettings). A temporary directory: everything is lost when the host (the MCP server's container) restarts. The
library and the CLI may pass another root, or set the product's environment variable.

Layout: <root>/<snapshot id>/manifest.json and the item files, <root>/comparisons/<before id>__<after id>/. JSON is UTF-8
with sorted keys, one space indentation and a trailing newline. Directories are 0700, files 0600.
"""

import contextlib
import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from horey.h_logger import get_logger
from horey.snapshot_contract.model import DEFAULT_RETENTION_LIMIT, StorageSettings

try:
    import fcntl
except ImportError:  # pragma: no cover - not on Linux / macOS
    fcntl = None  # type: ignore[assignment]

logger = get_logger()

MARKER_FILE_NAME = ".storage_created.json"
STORAGE_LOCK_FILE_NAME = ".storage.lock"
SNAPSHOT_LOCK_FILE_NAME = ".lock"
COMPARISONS_DIR_NAME = "comparisons"
MANIFEST_FILE_NAME = "manifest.json"
# At most this many snapshots per server (server key), incomplete ones included, unless the settings say otherwise.
RETENTION_LIMIT = DEFAULT_RETENTION_LIMIT
SNAPSHOT_ID_REGEX = re.compile(r"^\d{8}T\d{6}Z-[a-z0-9]+(?:-[a-z0-9]+)*-[0-9a-f]{6}$")
COMPARISON_ID_REGEX = re.compile(r"^(?P<before>[^_/]+)__(?P<after>[^_/]+)$")
SAFE_NAME_REGEX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
DIRECTORY_MODE = 0o700
FILE_MODE = 0o600
STORAGE_LOCK_WAIT_SECONDS = 30


class SnapshotNotFoundError(LookupError):
    """
    An unknown snapshot or comparison id.
    """


class SnapshotLockedError(RuntimeError):
    """
    Another call is writing the snapshot.
    """


class SnapshotIntegrityError(RuntimeError):
    """
    An imported archive does not match its manifest.
    """


def utc_now_iso() -> str:
    """
    The current UTC time, ISO 8601, seconds.

    :return:
    """

    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def dumps(value: Any) -> str:
    """
    The snapshot JSON format: sorted keys, one space indentation, UTF-8, trailing newline.

    :param value:
    :return:
    """

    return json.dumps(value, sort_keys=True, indent=1, ensure_ascii=False, default=str) + "\n"


def default_root(settings: StorageSettings) -> Path:
    """
    A product's storage root when no root and no environment variable is given.

    :param settings:
    :return: settings.default_directory, else <system temp>/horey_mcp/<product>/snapshots
    """

    return Path(settings.default_directory) if settings.default_directory else Path(tempfile.gettempdir()) / "horey_mcp" / settings.product / "snapshots"


def safe_name(value: Any) -> str:
    """
    A file name derived from product data (a uid, a variable name): used as is when it is a plain short name,
    else a slug plus a hash, so it can never traverse paths and long names stay short.

    :param value:
    :return:
    """

    text = str(value)
    if SAFE_NAME_REGEX.fullmatch(text) and text not in (".", ".."):
        return text
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.")[:60] or "item"
    return f"{slug}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def check_relative_path(relative_path: str) -> PurePosixPath:
    """
    A path inside a snapshot: relative, no "..", no empty parts.

    :param relative_path:
    :return:
    """

    path = PurePosixPath(str(relative_path).replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts) or str(relative_path).startswith("/"):
        raise ValueError(f"Invalid snapshot file path {relative_path!r}: expected a relative path like <section>/<item>.json")
    return path


class SnapshotStorage:
    """
    The snapshot and comparison files of one product, in one root directory.
    """

    _thread_locks: dict[str, threading.Lock] = {}
    _thread_locks_guard = threading.Lock()

    def __init__(self, settings: StorageSettings, root: str | Path | None = None, retention_limit: int | None = None) -> None:
        """
        :param settings: the product's storage settings
        :param root: default: the settings' environment variable, else default_root(settings)
        :param retention_limit: default: the settings'
        """

        self.settings = settings
        self.root = Path(root or os.environ.get(settings.environment_variable) or default_root(settings))
        self.retention_limit = retention_limit if retention_limit is not None else settings.retention_limit
        self.is_temporary = root is None and not os.environ.get(settings.environment_variable)

    # Directories and the marker.

    def ensure(self) -> None:
        """
        Create the root (0700) and the marker file that records since when the storage exists.

        :return:
        """

        self._make_directory(self.root)
        marker = self.root / MARKER_FILE_NAME
        if not marker.exists():
            self._write_file(marker, dumps({"created": utc_now_iso()}).encode("utf-8"))

    def created_at(self) -> str | None:
        """
        Since when the storage exists (the marker file), None when it does not exist.

        :return:
        """

        try:
            return json.loads((self.root / MARKER_FILE_NAME).read_text(encoding="utf-8")).get("created")
        except (OSError, ValueError):
            return None

    def describe(self) -> str:
        """
        Where snapshots are kept and since when, for messages.

        :return:
        """

        since = self.created_at()
        if self.is_temporary:
            where = f"a temporary directory ({self.root}) and are lost when the MCP server (its container) restarts"
        else:
            where = f"the directory {self.root}; unless it is on persistent storage they are lost when the MCP server (its container) restarts"
        return f"Snapshots are kept in {where}; the current storage exists since {since or 'now: it was empty or did not exist'}"

    def _make_directory(self, path: Path) -> None:
        """
        mkdir -p, the directory itself 0700.

        :param path:
        :return:
        """

        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, DIRECTORY_MODE)

    def _write_file(self, path: Path, data: bytes) -> None:
        """
        Atomic write: a 0600 temporary file in the same directory, renamed over the target.

        :param path:
        :param data:
        :return:
        """

        missing = []
        parent = path.parent
        while not parent.is_dir() and parent != parent.parent:
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            if directory == self.root or self.root in directory.parents:
                self._make_directory(directory)
            else:
                directory.mkdir(exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        file_descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
        try:
            with os.fdopen(file_descriptor, "wb") as file:
                file.write(data)
            os.chmod(temporary, FILE_MODE)
            os.replace(temporary, path)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink()
            raise

    # Snapshots.

    def check_snapshot_id(self, snapshot_id: str) -> str:
        """
        A snapshot id: <UTC yyyymmddThhmmssZ>-<label slug>-<6 hex>.

        :param snapshot_id:
        :return:
        """

        if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_REGEX.fullmatch(snapshot_id):
            raise ValueError(f"Invalid snapshot id {snapshot_id!r}: expected <UTC yyyymmddThhmmssZ>-<label>-<6 hex>, "
                             f"e.g. 20261220T030700Z-before-upgrade-3fa2c1; list them with {self.settings.tool('list')}")
        return snapshot_id

    def snapshot_path(self, snapshot_id: str) -> Path:
        """
        The directory of a snapshot (it may not exist).

        :param snapshot_id:
        :return:
        """

        return self.root / self.check_snapshot_id(snapshot_id)

    def exists(self, snapshot_id: str) -> bool:
        """
        Whether the snapshot has a manifest.

        :param snapshot_id:
        :return:
        """

        return (self.snapshot_path(snapshot_id) / MANIFEST_FILE_NAME).is_file()

    def not_found_error(self, snapshot_id: str, role: str = "snapshot") -> SnapshotNotFoundError:
        """
        The error for an unknown id: it says where snapshots are kept, that a restart loses them and since when the
        storage exists.

        :param snapshot_id:
        :param role: e.g. "baseline snapshot"
        :return:
        """

        return SnapshotNotFoundError(f"Unknown {role} {snapshot_id!r}. {self.describe()}. If the MCP server restarted since it was "
                                     f"created, it is gone: create a new snapshot (and a new baseline before an upgrade). "
                                     f"List the existing ones with {self.settings.tool('list')}.")

    def load_manifest(self, snapshot_id: str, role: str = "snapshot") -> dict[str, Any]:
        """
        A snapshot's manifest.

        :param snapshot_id:
        :param role: for the error, e.g. "baseline snapshot"
        :return:
        """

        path = self.snapshot_path(snapshot_id) / MANIFEST_FILE_NAME
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise self.not_found_error(snapshot_id, role) from None

    def load(self, snapshot_id: str) -> dict[str, Any]:
        """
        A snapshot's manifest, see load_manifest.

        :param snapshot_id:
        :return:
        """

        return self.load_manifest(snapshot_id)

    def write_manifest(self, snapshot_id: str, manifest: dict[str, Any]) -> None:
        """
        Write a snapshot's manifest.

        :param snapshot_id:
        :param manifest:
        :return:
        """

        self.ensure()
        self._make_directory(self.snapshot_path(snapshot_id))
        self._write_file(self.snapshot_path(snapshot_id) / MANIFEST_FILE_NAME, dumps(manifest).encode("utf-8"))

    def file_path(self, snapshot_id: str, relative_path: str) -> Path:
        """
        The full path of a file of a snapshot.

        :param snapshot_id:
        :param relative_path:
        :return:
        """

        return self.snapshot_path(snapshot_id).joinpath(*check_relative_path(relative_path).parts)

    def has_file(self, snapshot_id: str, relative_path: str) -> bool:
        """
        Whether a file of a snapshot exists.

        :param snapshot_id:
        :param relative_path:
        :return:
        """

        return self.file_path(snapshot_id, relative_path).is_file()

    def write_json(self, snapshot_id: str, relative_path: str, value: Any) -> None:
        """
        Write a JSON file of a snapshot.

        :param snapshot_id:
        :param relative_path:
        :param value:
        :return:
        """

        self._write_file(self.file_path(snapshot_id, relative_path), dumps(value).encode("utf-8"))

    def write_text(self, snapshot_id: str, relative_path: str, text: str) -> None:
        """
        Write a text file of a snapshot.

        :param snapshot_id:
        :param relative_path:
        :param text:
        :return:
        """

        self._write_file(self.file_path(snapshot_id, relative_path), text.encode("utf-8"))

    def write_gzip_json(self, snapshot_id: str, relative_path: str, value: Any) -> int:
        """
        Write a gzip compressed JSON file, byte-identical for the same value (no time in the gzip header).

        :param snapshot_id:
        :param relative_path:
        :param value:
        :return: the compressed size
        """

        data = gzip.compress(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8"),
                             compresslevel=6, mtime=0)
        self._write_file(self.file_path(snapshot_id, relative_path), data)
        return len(data)

    def read_json(self, snapshot_id: str, relative_path: str, default: Any = None) -> Any:
        """
        Read a JSON file of a snapshot (.gz files decompressed).

        :param snapshot_id:
        :param relative_path:
        :param default: returned when the file does not exist
        :return:
        """

        path = self.file_path(snapshot_id, relative_path)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return default
        return json.loads(gzip.decompress(data) if path.suffix == ".gz" else data)

    def read_text(self, snapshot_id: str, relative_path: str) -> str:
        """
        A file of a snapshot as text (.gz files decompressed).

        :param snapshot_id:
        :param relative_path:
        :return:
        """

        path = self.file_path(snapshot_id, relative_path)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise FileNotFoundError(f"Snapshot {snapshot_id} has no file {relative_path!r}: see the files listed in its manifest") from None
        return (gzip.decompress(data) if path.suffix == ".gz" else data).decode("utf-8")

    def list_files(self, snapshot_id: str, relative_dir: str) -> list[str]:
        """
        The file names in a directory of a snapshot, sorted; [] when it does not exist.

        :param snapshot_id:
        :param relative_dir:
        :return:
        """

        path = self.file_path(snapshot_id, relative_dir)
        if not path.is_dir():
            return []
        return sorted(entry.name for entry in path.iterdir() if entry.is_file() and not entry.name.startswith("."))

    def list_manifests(self) -> list[dict[str, Any]]:
        """
        Every readable snapshot manifest, oldest first.

        :return:
        """

        if not self.root.is_dir():
            return []
        manifests = []
        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir() or not SNAPSHOT_ID_REGEX.fullmatch(entry.name):
                continue
            try:
                manifests.append(json.loads((entry / MANIFEST_FILE_NAME).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                logger.warning(f"Snapshot directory {entry.name} has no readable manifest, ignored")
        return sorted(manifests, key=self.age_key)

    @staticmethod
    def age_key(manifest: dict[str, Any]) -> tuple[str, int, str]:
        """
        Oldest first: the creation second of the id, then the creation sequence, then the id.

        :param manifest:
        :return:
        """

        snapshot_id = str(manifest.get("snapshot_id") or "")
        return snapshot_id[:16], int(manifest.get("sequence") or 0), snapshot_id

    def list(self) -> list[dict[str, Any]]:
        """
        A summary per snapshot, oldest first: id, label, created, status, server key, configuration, product version
        ("<version_block>_version"), baseline, counts.

        :return:
        """

        return [{"snapshot_id": manifest.get("snapshot_id"), "label": manifest.get("label"), "created": manifest.get("created"),
                 "status": manifest.get("status"), "server_key": manifest.get("server_key"),
                 "configuration_name": manifest.get("configuration_name"),
                 self.settings.version_key: self.settings.product_version(manifest),
                 "baseline_snapshot_id": manifest.get("baseline_snapshot_id"), "counts": manifest.get("counts") or {}}
                for manifest in self.list_manifests()]

    def delete(self, snapshot_id: str) -> list[str]:
        """
        Delete a snapshot and the comparisons that used it. Fails when another call is writing it.

        :param snapshot_id:
        :return: the deleted comparison ids
        """

        path = self.snapshot_path(snapshot_id)
        if not path.is_dir():
            raise self.not_found_error(snapshot_id)
        with self.lock(snapshot_id):
            shutil.rmtree(path)
        deleted = []
        for comparison_id in self.list_comparisons():
            match = COMPARISON_ID_REGEX.fullmatch(comparison_id)
            if match and snapshot_id in (match.group("before"), match.group("after")):
                shutil.rmtree(self.root / COMPARISONS_DIR_NAME / comparison_id, ignore_errors=True)
                deleted.append(comparison_id)
        logger.info(f"Deleted snapshot {snapshot_id} and {len(deleted)} comparisons")
        return deleted

    # Locks.

    @classmethod
    def _thread_lock(cls, path: Path) -> threading.Lock:
        """
        A process wide lock per lock file, for platforms without fcntl.

        :param path:
        :return:
        """

        with cls._thread_locks_guard:
            return cls._thread_locks.setdefault(str(path), threading.Lock())

    @contextlib.contextmanager
    def _file_lock(self, path: Path, wait_seconds: float, busy_message: str) -> Iterator[None]:
        """
        An exclusive flock on the file (released when the process dies). Several threads of one process exclude each
        other too: each opens its own file description.

        :param path:
        :param wait_seconds: 0 - fail at once
        :param busy_message: the SnapshotLockedError text
        :return:
        """

        self._make_directory(path.parent)
        if fcntl is None:
            thread_lock = self._thread_lock(path)
            acquired = thread_lock.acquire(timeout=wait_seconds) if wait_seconds else thread_lock.acquire(blocking=False)
            if not acquired:
                raise SnapshotLockedError(busy_message)
            try:
                yield
            finally:
                thread_lock.release()
            return
        file_descriptor = os.open(path, os.O_RDWR | os.O_CREAT, FILE_MODE)
        try:
            deadline = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(file_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise SnapshotLockedError(busy_message) from None
                    time.sleep(0.05)
            os.ftruncate(file_descriptor, 0)
            os.write(file_descriptor, dumps({"pid": os.getpid(), "since": utc_now_iso()}).encode("utf-8"))
            try:
                yield
            finally:
                fcntl.flock(file_descriptor, fcntl.LOCK_UN)
        finally:
            os.close(file_descriptor)

    def lock(self, snapshot_id: str) -> contextlib.AbstractContextManager[None]:
        """
        One writer per snapshot: a second call fails at once with SnapshotLockedError naming the snapshot.

        :param snapshot_id:
        :return:
        """

        return self._file_lock(self.snapshot_path(snapshot_id) / SNAPSHOT_LOCK_FILE_NAME, 0,
                               f"Snapshot {snapshot_id} is being written by another call right now: wait for that call to "
                               f"return, then continue with {self.settings.tool('create')}(snapshot_id={snapshot_id!r}) or read it with "
                               f"{self.settings.tool('status')}")

    def is_locked(self, snapshot_id: str) -> bool:
        """
        Whether another call is writing the snapshot now.

        :param snapshot_id:
        :return:
        """

        try:
            with self.lock(snapshot_id):
                return False
        except SnapshotLockedError:
            return True

    def lock_storage(self) -> contextlib.AbstractContextManager[None]:
        """
        Serializes the creation of new snapshots and the retention: waits up to STORAGE_LOCK_WAIT_SECONDS.

        :return:
        """

        self.ensure()
        return self._file_lock(self.root / STORAGE_LOCK_FILE_NAME, STORAGE_LOCK_WAIT_SECONDS,
                               f"The snapshot storage {self.root} is busy creating another snapshot: retry in a minute")

    # Retention.

    def apply_retention(self, server_key: str, protected: set[str] | None = None) -> list[dict[str, Any]]:
        """
        Make room for one new snapshot of the server: at most retention_limit snapshots per server key, incomplete ones
        included. Never deleted: the protected ids (the new snapshot's baseline). Deleted first: failed snapshots, then
        the oldest snapshot that is not the baseline of another kept snapshot, else the oldest candidate. The
        comparisons that used a deleted snapshot are deleted with it.

        :param server_key:
        :param protected:
        :return: [{"snapshot_id", "label", "created", "status", "comparisons_deleted"}]
        """

        protected = protected or set()
        snapshots = [manifest for manifest in self.list_manifests() if manifest.get("server_key") == server_key]
        deleted: list[dict[str, Any]] = []
        while len(snapshots) >= self.retention_limit:
            candidates = [manifest for manifest in snapshots if manifest.get("snapshot_id") not in protected]
            if not candidates:
                break
            baselines = {manifest.get("baseline_snapshot_id") for manifest in snapshots if manifest.get("baseline_snapshot_id")}
            pool = ([manifest for manifest in candidates if manifest.get("status") == "failed"]
                    or [manifest for manifest in candidates if manifest.get("snapshot_id") not in baselines] or candidates)
            victim = min(pool, key=self.age_key)
            comparisons = self.delete(victim["snapshot_id"])
            deleted.append({"snapshot_id": victim["snapshot_id"], "label": victim.get("label"), "created": victim.get("created"),
                            "status": victim.get("status"), "comparisons_deleted": comparisons})
            snapshots.remove(victim)
        if deleted:
            logger.info(f"Retention deleted {len(deleted)} snapshots of {server_key}: {[item['snapshot_id'] for item in deleted]}")
        return deleted

    # Integrity.

    def file_inventory(self, snapshot_id: str) -> dict[str, dict[str, Any]]:
        """
        Every file of a snapshot but the manifest and the dot files: {relative path: {"sha256", "bytes"}}.

        :param snapshot_id:
        :return:
        """

        base = self.snapshot_path(snapshot_id)
        inventory = {}
        for path in sorted(base.rglob("*")):
            relative = path.relative_to(base)
            if not path.is_file() or any(part.startswith(".") for part in relative.parts) or str(relative) == MANIFEST_FILE_NAME:
                continue
            data = path.read_bytes()
            inventory[relative.as_posix()] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        return inventory

    def verify(self, snapshot_id: str, manifest: dict[str, Any] | None = None) -> list[str]:
        """
        The files of a snapshot checked against the manifest's sha256 and sizes.

        :param snapshot_id:
        :param manifest:
        :return: problems, e.g. "modified: section-horey/item-horey.json"
        """

        manifest = manifest if manifest is not None else self.load_manifest(snapshot_id)
        expected = manifest.get("files") or {}
        actual = self.file_inventory(snapshot_id)
        problems = [f"missing: {path}" for path in sorted(set(expected) - set(actual))]
        problems += [f"modified: {path}" for path in sorted(set(expected) & set(actual)) if expected[path].get("sha256") != actual[path]["sha256"]]
        problems += [f"unexpected: {path}" for path in sorted(set(actual) - set(expected))]
        return problems

    # Comparisons.

    def comparison_id(self, before_id: str, after_id: str) -> str:
        """
        <before id>__<after id>.

        :param before_id:
        :param after_id:
        :return:
        """

        return f"{self.check_snapshot_id(before_id)}__{self.check_snapshot_id(after_id)}"

    def comparison_path(self, comparison_id: str) -> Path:
        """
        The directory of a comparison.

        :param comparison_id:
        :return:
        """

        match = COMPARISON_ID_REGEX.fullmatch(comparison_id) if isinstance(comparison_id, str) else None
        if match is None:
            raise ValueError(f"Invalid comparison id {comparison_id!r}: expected <before snapshot id>__<after snapshot id>, as "
                             f"{self.settings.tool('compare')} returns it")
        self.check_snapshot_id(match.group("before"))
        self.check_snapshot_id(match.group("after"))
        return self.root / COMPARISONS_DIR_NAME / comparison_id

    def list_comparisons(self) -> list[str]:
        """
        The comparison ids.

        :return:
        """

        path = self.root / COMPARISONS_DIR_NAME
        return sorted(entry.name for entry in path.iterdir() if entry.is_dir()) if path.is_dir() else []

    def write_comparison_file(self, comparison_id: str, file_name: str, data: str) -> None:
        """
        Write a comparison file.

        :param comparison_id:
        :param file_name:
        :param data:
        :return:
        """

        self.ensure()
        self._make_directory(self.root / COMPARISONS_DIR_NAME)
        path = self.comparison_path(comparison_id)
        self._make_directory(path)
        self._write_file(path / safe_name(file_name), data.encode("utf-8"))

    def read_comparison_file(self, comparison_id: str, file_name: str) -> str:
        """
        A comparison file as text.

        :param comparison_id:
        :param file_name:
        :return:
        """

        path = self.comparison_path(comparison_id) / safe_name(file_name)
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise SnapshotNotFoundError(f"Unknown comparison {comparison_id!r} (or it has no {file_name}). {self.describe()}. "
                                        f"Run {self.settings.tool('compare')} again to create it.") from None

    # Export and import.

    def export(self, snapshot_id: str, path: str | Path) -> str:
        """
        Pack a snapshot into a tar.gz archive.

        :param snapshot_id:
        :param path: the archive to write
        :return: the archive path
        """

        manifest = self.load_manifest(snapshot_id)
        if manifest.get("status") != "complete":
            raise ValueError(f"Snapshot {snapshot_id} is {manifest.get('status')}: only complete snapshots can be exported")
        base = self.snapshot_path(snapshot_id)
        with tarfile.open(path, "w:gz") as archive:
            for file_path in sorted(base.rglob("*")):
                relative = file_path.relative_to(base)
                if file_path.is_file() and not any(part.startswith(".") for part in relative.parts):
                    archive.add(file_path, arcname=f"{snapshot_id}/{relative.as_posix()}", recursive=False)
        return str(path)

    def import_snapshot(self, path: str | Path) -> str:
        """
        Import a snapshot archive made by export: members checked (one snapshot directory, regular files only, no path
        traversal), files verified against the manifest's checksums.

        :param path:
        :return: the snapshot id
        """

        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            snapshot_ids = {PurePosixPath(member.name).parts[0] for member in members if PurePosixPath(member.name).parts}
            if len(snapshot_ids) != 1:
                raise SnapshotIntegrityError(f"{path} must contain exactly one snapshot directory, found {sorted(snapshot_ids)}")
            snapshot_id = self.check_snapshot_id(snapshot_ids.pop())
            if self.snapshot_path(snapshot_id).exists():
                raise ValueError(f"Snapshot {snapshot_id} exists already: delete it first")
            self.ensure()
            staging = Path(tempfile.mkdtemp(prefix=".import-", dir=self.root))
            try:
                for member in members:
                    relative = check_relative_path(member.name)
                    if member.isdir():
                        continue
                    if not member.isfile() or relative.parts[0] != snapshot_id or len(relative.parts) < 2:
                        raise SnapshotIntegrityError(f"{path}: unexpected archive member {member.name!r}")
                    source = archive.extractfile(member)
                    if source is None:
                        raise SnapshotIntegrityError(f"{path}: unreadable archive member {member.name!r}")
                    target = staging.joinpath(*relative.parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read())
                os.replace(staging / snapshot_id, self.snapshot_path(snapshot_id))
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        problems = self.verify(snapshot_id)
        for file_path in [self.snapshot_path(snapshot_id), *self.snapshot_path(snapshot_id).rglob("*")]:
            os.chmod(file_path, DIRECTORY_MODE if file_path.is_dir() else FILE_MODE)
        if problems:
            shutil.rmtree(self.snapshot_path(snapshot_id), ignore_errors=True)
            raise SnapshotIntegrityError(f"{path}: the files do not match the manifest: {problems[:10]}")
        return snapshot_id
