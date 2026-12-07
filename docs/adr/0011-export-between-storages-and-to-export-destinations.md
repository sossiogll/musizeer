# ADR-0011: Exporting tracks and albums between storages and to export destinations

**Status:** Proposed — awaiting decision (the maintainer approved the direction on 2026-12-07, see "Decisions of the
maintainer"; the record is accepted when he accepts this text)
**Date:** 2026-12-07
**Deciders:** @sossiogll (maintainer)
**Related:** ADR-0003 (workspaces), ADR-0007 (the contract only grows within a major), ADR-0008 (root folders, atomic
`store`, `library_folder_not_set`), ADR-0002 (provider instances, still Proposed)

## Context

### What is asked

1. **Export a track or a whole album from the storage that holds it to another storage provider**, for example from a
   local folder to an FTP server, and back.
2. **Send tracks to a program that makes a disc of them.** The first one is burnarr, the owner's burning service (a
   FastAPI service on the home server with the drive): it collects files in a staging session, builds the image and
   burns it. The same shape fits any "collect, then produce something" program.

### What exists today

- **One active storage.** The setting `storage_provider` names it (`app/core/settings_catalog.py:631`) and
  `services/storage.resolve_storage_provider` resolves it (`app/services/storage.py:12`). The registry holds every
  installed storage provider, not only the active one (`app/services/provider_registry.py:77,95,113`).
- **Every library file has one home.** `LibraryEntry.file_path` is unique and relative to the root of the storage named
  in `LibraryEntry.storage_provider` (`app/db/models.py:198-219`).
- **The storage contract** (`sdk/src/musizeer_sdk/interfaces.py:554-631`): `store` (atomic, ADR-0008 §6), `exists`,
  `stream`, `delete`, and the optional `size` and `list_files`. `stream` hands back a file in the workspace, a URL or
  chunks; `Workspace.local_file` turns a file or chunks into a local path, and gives `None` for a URL, which the host
  does not download (`app/services/workspace.py:82-93`).
- **Files cross the boundary through workspaces** (ADR-0003). A file read from one provider and given to another is
  staged by the socket transport into the second one's folder (`services/provider_socket.py`).
- **Roles are a closed table** (`sdk/src/musizeer_sdk/manifest.py:39-46`): `metadata`, `download`, `lyrics`, `storage`,
  `sync`, `identification`. A catalog entry with a role the host does not know is refused with "unknown roles"
  (`app/core/catalog.py:194-196`), and the gateway refuses it in the desired set
  (`gateway/musizeer_gateway/desired.py:97-99`). A running provider with such a role fails in `register`, and the
  registry records it as rejected (`app/services/provider_registry.py:154-157,177-178`).
- **User jobs** (`app/services/library_jobs.py`): a run is persisted `queued` before its task is enqueued, at most one
  active run per user and kind (partial unique index), progress throttled, `reap_stale` closes what no worker will
  finish.

### Why a disc program is not a storage provider

| Storage method | On a program that burns discs |
|---|---|
| `store` | It works, but only into an open staging session: the file reaches the disc later, if the owner burns it. |
| `exists` | It holds only while the session is open. After the burn the file is on a disc that may not be in the drive. |
| `stream` | Only with that disc in the drive. A music server cannot rely on it. |
| `delete` | Impossible once a write-once disc is burned. |

A `LibraryEntry` whose `storage_provider` named such a program would be false as soon as the disc left the drive. The
disc is an **exported copy**, not the home of the track.

### Constraints that are not negotiable

- **The Golden Rule** (CLAUDE.md): the host never knows which program is on the other side. No `if name ==`, no section
  of the UI for one destination.
- **Within major 6 the contract only grows** (ADR-0007 §3.1). A provider built on an older minor keeps working, and a
  host of an older minor refuses explicitly what it cannot speak.
- **A file appears atomically or not at all** (ADR-0008 §6). An export never writes a partial file under its final
  name.
- **The library stays where it is.** An export never changes `LibraryEntry`.
- **The repository is public:** this record, the code and the pull requests do not name private providers.

## Options considered

### A. The disc program as a `StorageProvider` — rejected

It would implement `store` into its staging session, and answer `exists`, `stream` and `delete` with refusals or
guesses. Rejected for the reasons in the table above: three of the four abstract methods would lie, and making it the
active storage would put the library on a disc.

### B. An optional batch capability on `StorageProvider` — rejected

It would add `supports_batches()` and the batch methods to the storage contract. The disc program would still have to
implement the four abstract methods. It mixes two meanings in one role: "where the library lives" and "where copies are
sent".

### C. A new role, `export`, with its own small contract — recommended

A provider that fills the role `export` is a place copies are **sent** to, in batches. The host never reads from it,
never streams from it and never records a library file on it. A program like burnarr fills only this role. A storage
provider is also an export target, through the methods it already has (§1); it does not fill the new role.

### D. The host talks to the disc program directly — rejected

A client for one program inside `services/` breaks the Golden Rule and puts the program's API, credentials and errors in
the core.

## Decision (recommended)

### 1. One copy engine, two kinds of target

An export is a **one-off copy**. For every file of the selection the host:

1. resolves the `LibraryEntry` and its storage. An entry with `missing_since` is not exported (`source_missing`);
2. reads the file through that storage's `stream` into a workspace (ADR-0003). One file at a time, so the peak disk use
   is one file, never the selection. A source that answers only with a URL is refused with `source_url_only` (open
   question 1);
3. writes it to the target:
   - **a storage provider:** `store(source, relative_dest)`, then `size` to check it;
   - **an export destination:** `add_file` to the open batch (§2);
4. removes the workspace, whatever the outcome.

The source and the target are always two different providers. Exporting from a storage to itself is refused
(`same_provider`).

**The path on the target is the path in the library.** `relative_dest` is the source's `LibraryEntry.file_path`, so an
album keeps its folders. An export destination may lay files out its own way; that is its business.

**No silent overwrite.** Before `store` the host asks `exists`; a file already there is `destination_exists` for that
file, and the export goes on with the next one. This is a check followed by a write: two exports to the same path at
the same moment could still both write. `store` promises atomicity, not exclusivity. A "do not replace" flag on
`store` would be a contract addition of its own (open question 2).

**Verification.** After `store`, `size` must equal the source's size. A storage that cannot tell (`size` returns
`None`) gives the outcome `copied_unverified`, never `copied`. A different size is `size_mismatch`, and the host
removes the file it wrote with `delete`.

**A storage target needs its library folder.** A storage provider whose `library_folder_setting` holds no value is
refused as a target with `library_folder_not_set` (ADR-0008).

### 2. The `export` role

```python
@dataclass(frozen=True)
class ExportMeasure:
    """How much of one format of the destination a batch uses. ``key`` and ``label`` are the destination's own
    (the host shows them and never interprets them); ``unit`` is ``"bytes"`` or ``"milliseconds"``."""
    key: str
    label: str
    unit: str
    used: int
    capacity: int | None            # None: not known now (no medium, say); the host never guesses it

@dataclass(frozen=True)
class ExportSpace:
    measures: tuple[ExportMeasure, ...]

class ExportDestinationProvider(BaseProvider, ABC):
    @abstractmethod
    def open_batch(self, batch_id: str, title: str, session: AuthSession) -> ExportSpace:
        """Opens the batch ``batch_id`` (chosen by the host), or returns the one already open with that id: a
        retry after a timeout never opens a second batch. ``title`` is for the destination's own UI."""

    @abstractmethod
    def add_file(self, batch_id: str, source: WorkspaceFile, relative_dest: str, track: Track | None,
                 session: AuthSession) -> ExportSpace:
        """Adds a file, with what the host knows of it (title, artist, album, track and disc number, duration).
        Adding the same ``relative_dest`` again with the same bytes is not a second file."""

    @abstractmethod
    def deliver(self, batch_id: str, session: AuthSession) -> None:
        """The batch is complete: from now on it is the destination's. Delivering it again changes nothing."""

    @abstractmethod
    def cancel_batch(self, batch_id: str, session: AuthSession) -> bool:
        """Discards a batch that was not delivered. False when there is nothing to discard."""
```

- **What happens after `deliver` is the destination's.** For a disc program the owner chooses there between a data disc
  and an audio CD, the label and the speed, and burns (decision of 2026-12-07). The host's work ends with the delivery.
  Disc parameters sent at delivery would be a later addition, only with a use for them.
- **Definitive refusals** raise `ExportDeclined(code, message)` (in `musizeer_sdk.errors`, like `DownloadDeclined`): the
  batch is closed, the drive is busy, the file is in a format it does not take. Any other exception is "unreachable",
  and the host may retry.
- **The space is data the destination declares, and the policy is the host's.** The format is not chosen while files
  are added, so the destination returns one measure per format it offers: bytes for a data disc, milliseconds for an
  audio CD. Before each file the host computes what the batch would use. It refuses the file (`does_not_fit`) only
  when **no** measure with a known capacity can take it. If some measures fit and others do not, it adds the file and
  reports which formats are excluded. When no capacity is known, it adds and says so. The destination checks again when
  it burns.
- **`track`** is the SDK's `Track`. A destination that needs the duration (an audio CD) has it without decoding the
  file.

### 3. The run

An export is a user job of a new kind, `export`, run like the library jobs (`services/library_jobs.py`): persisted
before it is enqueued, claimed by the worker, progress throttled, closed by `reap_stale` when no worker will finish it.
Like those jobs, a user has at most one active export: a second request while one runs returns that run. For an export
destination, the batch id **is** the run id, so a call retried after a timeout reaches the same batch. A run that ends
failed (a definitive refusal, or closed by `reap_stale` after its worker was lost) calls `cancel_batch`, best effort.
The destination still needs its own expiry for a batch nobody closes.

Every file of the run has an outcome with a stable code, in a table of its own (`export_items`: run, entry, target path,
outcome, code). The run's summary is computed from those rows, never typed by hand:

| Outcome | Codes |
|---|---|
| done | `copied`, `copied_unverified`, `added` |
| not done, definitive | `source_missing`, `source_storage_absent` (the entry's storage provider is not installed), `source_url_only`, `destination_exists`, `does_not_fit`, `size_mismatch`, `destination_declined:<code>` |
| not done, can be retried | `source_unreachable`, `destination_unreachable` |

**The selection is bounded.** One export takes at most `export_max_items` files, an admin setting with default 500. A
larger selection is refused whole, never cut.

### 4. Who exports

In the first phase **only admins** export: the targets are providers the admin configured, and an export writes to
them. A grant for users is open question 4.

### 5. The contract grows within major 6

The role `export`, its two dataclasses and `ExportDeclined` arrive in **SDK 6.2**. Nothing of 6.0 or 6.1 changes:

- a provider built on an older minor never declares the role, and the host never calls these methods on it;
- a host of an older minor that meets a provider filling `export` refuses it by name: "unknown roles: export" in the
  catalog, refused by the gateway of the same release, rejected in the registry. It is listed and not installable,
  the same treatment as another contract version gets;
- the new types travel only in calls to a provider that declares the role (CLAUDE.md, "a new wire type ... travels only
  through a new optional method or capability the peer declares").

A provider that fills `export` may fill other roles too. Roles do not exclude each other.

### 6. UI

- **On a track and on an album:** "Export…", then the choice of target. The choice lists the other storage providers
  and the export destinations by their labels; the host draws them from the registry, without naming any.
- **For an export destination:** the measures while the batch fills, with what the destination calls each format, then
  "Deliver".
- **In Administration:** the runs with their outcomes, each file with its code.

## Consequences

- The library does not change. An exported copy is not tracked. A track exported twice to the same storage meets
  `destination_exists` the second time.
- Two storages of the same type (two FTP servers) are one provider until ADR-0002 is decided. Until then a storage-type
  target is one per provider.
- A destination program must give an API for batches. For burnarr that work is gll-lab#180: the batch API, a key for
  services, stable error codes, a known capacity, staging that survives an error.
- The destination's own provider (the client of its API) lives in a provider repository, with the program's address in
  `egress_from_settings` and its key as a secret setting, like any other provider.

## Implementation plan

1. **Storage to storage (host only, no SDK change):** the engine of §1, the job kind `export`, `export_items` (an
   `expand` migration), the routes, `export_max_items`. Tests with fake storages: a missing source, an existing
   destination, `size` that returns `None`, a mismatch, a URL-only source, the ceiling.
2. **SDK 6.2:** the role `export`, `ExportMeasure`, `ExportSpace`, `ExportDeclined`, the conformance checks, the catalog
   and registry knowing the role, and the contract-evolution tests against the oldest runner of the major.
3. **Host, export destinations:** batch open, add, deliver and cancel in the engine, the space policy of §2, the UI of
   §6.
   Tests with a fake destination: a retried open, the same file added twice, a run that fails after the open.
4. **The burnarr provider**, after gll-lab#180.

## Open questions

1. **A source that answers only with a URL.** The host does not download URLs today. Refuse (`source_url_only`, the
   recommendation for phase 1), or let the copy engine fetch it as the stream proxy does?
2. **A "do not replace" store.** Is the race of §1 (two exports to the same path at the same moment) worth a flag on
   `store` that providers implement?
3. **The ceiling:** is 500 files right for one export?
4. **Users:** may a user who is not an admin export, and to which targets?

## Decisions of the maintainer (2026-12-07)

Given in conversation, before this text was written (gll-lab#179):

- **The direction is approved:** an export between storages, and the disc program as an export destination rather
  than a storage.
- **An export is a one-off copy.** Musizeer does not record where a track was copied, and there is no "move".
- **The burn is started from the destination, and there the choice between a data disc and an audio CD is made.**
  Musizeer delivers files and their metadata, not disc parameters.
