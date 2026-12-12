# Third-party dependency and source notices

The exact-version inventory for the 70 lock entries (the GrantFence project plus 69 third-party
packages) is recorded in [`dependency-license-inventory.csv`](dependency-license-inventory.csv)
and its [JSON source](dependency-license-inventory.json).
The inventory captures package version, declared license metadata, included license notice paths,
and whether the package was installed on the checked macOS host. It is metadata collection, not a
legal review; dependency metadata rows remain marked `METADATA_DECLARED_NOT_LEGALLY_REVIEWED`.

The final dependency audit checked 65 macOS-applicable locked distributions with `pip-audit 2.9.0`
and found no known vulnerability after pytest was updated to 9.0.3. The three lock entries excluded
by current-host platform markers (`colorama`, `httpx2-jsfetch`, and `pywin32`) were queried
individually through OSV and returned no known vulnerabilities. The local macOS machine did not
install the Windows-only `colorama`/`pywin32` or Emscripten-only `httpx2-jsfetch` artifacts. Exact
scan results are retained in the maintainer review archive; the source package includes this scope
summary and the current lockfile.

The three platform-specific entries previously unresolved were inspected at their exact locked
versions and artifact hashes:

| Dependency | Platform scope | Notice |
|---|---|---|
| `colorama==0.4.6` | Windows development/test dependency | BSD-3-Clause; retain its `LICENSE.txt` |
| `httpx2-jsfetch==1.0` | Emscripten transport dependency | BSD-3-Clause; retain `LICENSE.md` |
| `pywin32==312` | Windows MCP extra | Preserve all bundled component notices. Its wheel metadata says PSF, but includes LGPL-2.1 text for adodbapi, BSD-style pywin32 terms, MIT for MAPI Stub Library, and Scintilla/PSF-derived notices. |

Exact wheel hashes and extracted license-file observations are retained in the maintainer review
archive. Preserve applicable upstream notices when redistributing the corresponding platform
environment.

Apache-2.0 remains a proposal only. There is no canonical project `LICENSE` file because the owner
has not approved the project license. Source provenance and rights also require owner attestation;
see the owner review packet. The local scan did not find
external source snippets but cannot establish authorship or rights.
