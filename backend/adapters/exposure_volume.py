"""Verify a dedicated sibling of replaceable backup sets on independent local media."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from backend.adapters.paths import Storage
from backend.domain.errors import ExposureFailure

_PROBE = r"""
$ErrorActionPreference = 'Stop'
$rows = foreach ($letter in $env:PYPYTHIA_PROBE_DRIVES.ToCharArray()) {
    $volume = Get-Volume -DriveLetter $letter
    $disk = @(Get-Partition -DriveLetter $letter | Get-Disk)
    if ($disk.Count -ne 1 -or $volume.FileSystem -ne 'NTFS' -or
        $disk[0].BusType -notin 'NVMe','SATA','USB','SAS','ATA' -or
        $disk[0].IsOffline -or $disk[0].IsReadOnly) { throw 'Unsupported volume' }
    [pscustomobject]@{
        drive = [string]$letter
        number = $disk[0].Number
        id = $disk[0].UniqueId.Trim().ToUpperInvariant()
        volume = $volume.UniqueId
    }
}
ConvertTo-Json -Compress -InputObject @($rows)
"""


def _drive(root: Path) -> str:
    """Reject remote, relative, aliased and mounted-folder locations before probing."""
    if not root.is_absolute() or not re.fullmatch("[A-Za-z]:", root.drive):
        raise ExposureFailure("Use an absolute local drive path")
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ExposureFailure("Use a resolved directory")
    for part in (root, *root.parents):
        if (
            part.is_junction()
            or part.is_symlink()
            or (part / ".git").exists()
            or ((part / "HEAD").is_file() and (part / "objects").is_dir())
        ):
            raise ExposureFailure("Use a direct directory outside Git")
    return root.drive[0].upper()


def independent(root: Path, storage: Storage) -> str:
    """Return an opaque binding to this volume only after positively verifying separation.

    Raises:
        ExposureFailure: No supported physical mapping, missing media or shared disk.
    """
    try:
        target = _drive(root)
        sources = {_drive(path) for path in storage.directories()}
        if target in sources:
            raise ExposureFailure("Choose a separate physical disk")
        drives = target + "".join(sorted(sources))
        result = subprocess.run(
            [
                Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _PROBE,
            ],
            env={**os.environ, "PYPYTHIA_PROBE_DRIVES": drives},
            capture_output=True,
            check=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or [r["drive"] for r in rows] != list(drives):
            raise ExposureFailure("Incomplete volume mapping")
        disk = rows[0]
        for row in rows:
            if not row["id"] or not row["volume"] or type(row["number"]) is not int:
                raise ExposureFailure("Unknown volume identity")
        if any(disk["number"] == r["number"] or disk["id"] == r["id"] for r in rows[1:]):
            raise ExposureFailure("Choose a separate physical disk")
        return hashlib.sha256((disk["id"] + "\n" + disk["volume"]).encode()).hexdigest()
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        raise ExposureFailure("Cannot verify independent exposure volume") from exc
