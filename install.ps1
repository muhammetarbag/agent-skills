<#
.SYNOPSIS
  Installs this repo's agent skills into Antigravity (agy) and other agent skill folders on Windows.

.DESCRIPTION
  Works two ways:
    1) Remote (no local files):  irm https://raw.githubusercontent.com/<owner>/<repo>/main/install.ps1 | iex
    2) Local clone / extracted zip:  .\install.ps1

  Default target is the Antigravity CLI/App global skills folder:
      %USERPROFILE%\.gemini\config\skills

.PARAMETER Repo
  GitHub repo (owner/name) used when the script runs without local skills next to it.

.PARAMETER Ref
  Branch or tag to download. Default: main.

.PARAMETER Target
  One or more destination folders. Defaults to the Antigravity global folder.

.PARAMETER KeepBackup
  Existing skill folders are moved to <target>\_backup-<timestamp> before copying.
  Use -KeepBackup:$false to overwrite in place with no backup.

.PARAMETER List
  Only print what would be installed.

.EXAMPLE
  .\install.ps1 -Target "$HOME\.claude\skills" -Target "$HOME\.agents\skills"
#>
[CmdletBinding()]
param(
    [string]$Repo = 'muhammetarbag/agent-skills',
    [string]$Ref = 'main',
    [string[]]$Target,
    [bool]$KeepBackup = $true,
    [switch]$List
)

$ErrorActionPreference = 'Stop'
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
    # Older/newer hosts that already default to TLS 1.2+ throw here; harmless.
}

if (-not $Target -or $Target.Count -eq 0) {
    $Target = @((Join-Path $HOME '.gemini\config\skills'))
}

$stage = Join-Path ([IO.Path]::GetTempPath()) ('agent-skills-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $stage -Force | Out-Null

try {
    $source = $null

    if ($PSScriptRoot) {
        $candidate = Join-Path $PSScriptRoot 'skills'
        if (Test-Path -LiteralPath $candidate -PathType Container) {
            $source = $candidate
            Write-Host "Source: local repo ($source)"
        }
    }

    if (-not $source) {
        $zip = Join-Path $stage 'repo.zip'
        $url = 'https://codeload.github.com/' + $Repo + '/zip/refs/heads/' + $Ref
        Write-Host "Downloading $url"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        Expand-Archive -LiteralPath $zip -DestinationPath $stage -Force

        $root = Get-ChildItem -LiteralPath $stage -Directory |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'skills') -PathType Container } |
            Select-Object -First 1
        if (-not $root) { throw "Archive does not contain a skills/ folder." }
        $source = Join-Path $root.FullName 'skills'
    }

    $skills = @(Get-ChildItem -LiteralPath $source -Directory | Sort-Object Name)
    if ($skills.Count -eq 0) { throw "No skills found in $source" }

    Write-Host ("Found {0} skills: {1}" -f $skills.Count, (($skills | ForEach-Object { $_.Name }) -join ', '))
    if ($List) { return }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'

    foreach ($destRoot in $Target) {
        New-Item -ItemType Directory -Path $destRoot -Force | Out-Null

        $backupRoot = $null
        if ($KeepBackup) { $backupRoot = Join-Path $destRoot ('_backup-' + $stamp) }

        $copied = 0
        foreach ($skill in $skills) {
            $dest = Join-Path $destRoot $skill.Name
            if (Test-Path -LiteralPath $dest) {
                if ($KeepBackup) {
                    New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
                    Move-Item -LiteralPath $dest -Destination (Join-Path $backupRoot $skill.Name) -Force
                } else {
                    Remove-Item -LiteralPath $dest -Recurse -Force
                }
            }
            Copy-Item -LiteralPath $skill.FullName -Destination $dest -Recurse -Force
            if (-not (Test-Path -LiteralPath (Join-Path $dest 'SKILL.md'))) {
                throw "Copy failed (no SKILL.md): $dest"
            }
            $copied++
        }

        $backupNote = ''
        if ($backupRoot -and (Test-Path -LiteralPath $backupRoot)) { $backupNote = " (replaced skills backed up in $backupRoot)" }
        Write-Host ("Installed {0} skills -> {1}{2}" -f $copied, $destRoot, $backupNote)
    }

    Write-Host ''
    Write-Host 'Done. Open a new shell and run: agy'
    Write-Host 'Skills show up under Customizations > Skills in the Antigravity agent panel.'
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
