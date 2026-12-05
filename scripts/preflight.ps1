[CmdletBinding()]
param(
    [switch]$Release,
    [switch]$SkipDocShaCheck,
    [int]$MaxProcessLines = 250,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$PythonExe = $Python
if (-not $PythonExe) {
    if (Get-Command "py" -ErrorAction SilentlyContinue) {
        $PythonExe = "py"
    } elseif (Get-Command "python" -ErrorAction SilentlyContinue) {
        $PythonExe = "python"
    }
}
if (-not $PythonExe -or -not (Get-Command $PythonExe -ErrorAction SilentlyContinue)) {
    throw "Cannot locate Python executable (tried '$Python', 'py', 'python')."
}

function Read-Utf8Text([string]$Path) {
    return [System.IO.File]::ReadAllText((Resolve-Path $Path).Path, [System.Text.UTF8Encoding]::new($false))
}

$failures = [System.Collections.Generic.List[string]]::new()
function Fail-Check([string]$Message) {
    $failures.Add($Message)
    Write-Host "FAIL: $Message" -ForegroundColor Red
}

Write-Host "== Preflight Check ==" -ForegroundColor Cyan

# 1. Read APP_VERSION
$Version = (& $PythonExe -c "from mc_launcher import APP_VERSION; print(APP_VERSION)").Trim()
if ($LASTEXITCODE -ne 0 -or -not $Version) {
    throw "Cannot read APP_VERSION from mc_launcher/__init__.py"
}
Write-Host "APP_VERSION: $Version"

# 2. Security scan across mc_launcher/**/*.py
$bannedPattern = 'shell\s*=\s*True|verify\s*=\s*False|_create_unverified_context'
$pyFiles = Get-ChildItem -Path (Join-Path $Root "mc_launcher") -Recurse -Filter "*.py"
foreach ($file in $pyFiles) {
    $matches = Select-String -Path $file.FullName -Pattern $bannedPattern
    foreach ($m in $matches) {
        Fail-Check "Banned security pattern in $($file.FullName):$($m.LineNumber): $($m.Line.Trim())"
    }
}

# 3. Git hygiene: ensure no secret/local-only files are tracked
$trackedFiles = git ls-files
if ($LASTEXITCODE -ne 0) {
    throw "git ls-files failed"
}
$forbiddenTracked = '(^|/)(account\.dat|HANDOFF\.local\.md|DSH-HANDOFF\.local\.md|config\.json|\.env\.local|_cf_builtin\.py)$|\.log$'
foreach ($rel in $trackedFiles) {
    if ($rel -match $forbiddenTracked) {
        Fail-Check "Forbidden local/secret file is tracked by git: $rel"
    }
}

# Scan non-test source/doc files for potential real GUIDs (client IDs / tenant IDs)
$guidPattern = '\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b'
$allowedGuids = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$null = $allowedGuids.Add("00000000-0000-0000-0000-000000000000")

$scanTargets = [System.Collections.Generic.List[string]]::new()
foreach ($file in $pyFiles) {
    $scanTargets.Add($file.FullName)
}
foreach ($doc in @("README.md", "AGENTS.md", "process.md")) {
    $full = Join-Path $Root $doc
    if (Test-Path $full) { $scanTargets.Add($full) }
}
$docsDir = Join-Path $Root "docs"
if (Test-Path $docsDir) {
    foreach ($file in (Get-ChildItem -Path $docsDir -Recurse -Filter "*.md")) {
        $scanTargets.Add($file.FullName)
    }
}
$cfKeyPattern = '\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}'
foreach ($target in $scanTargets) {
    $guidMatches = Select-String -Path $target -Pattern $guidPattern -AllMatches
    foreach ($gm in $guidMatches) {
        foreach ($m in $gm.Matches) {
            if (-not $allowedGuids.Contains($m.Value)) {
                Fail-Check "Potential unredacted GUID ($($m.Value)) in ${target}:$($gm.LineNumber)"
            }
        }
    }
    $cfMatches = Select-String -Path $target -Pattern $cfKeyPattern -AllMatches
    foreach ($cm in $cfMatches) {
        Fail-Check "Potential CurseForge API key leak in ${target}:$($cm.LineNumber)"
    }
}

# 4. process.md line count check
$processPath = Join-Path $Root "process.md"
if (-not (Test-Path $processPath)) {
    Fail-Check "process.md is missing"
} else {
    $processLines = (Read-Utf8Text $processPath) -split "\r?\n"
    if ($processLines.Count -gt $MaxProcessLines) {
        Fail-Check "process.md has $($processLines.Count) lines (max $MaxProcessLines)"
    } else {
        Write-Host "process.md lines: $($processLines.Count) / $MaxProcessLines"
    }
}

# 5-7. Release gate checks
if ($Release) {
    Write-Host "== Release Gate ($Version) ==" -ForegroundColor Cyan

    foreach ($doc in @("README.md", "AGENTS.md", "process.md")) {
        $docPath = Join-Path $Root $doc
        if (-not (Test-Path $docPath)) {
            Fail-Check "$doc is missing"
            continue
        }
        $content = Read-Utf8Text $docPath
        if (-not $content.Contains($Version)) {
            Fail-Check "$doc does not mention current APP_VERSION ($Version)"
        }
    }

    $zipPath = Join-Path $Root "release\MinecraftLauncher-$Version-win64.zip"
    if (-not (Test-Path $zipPath)) {
        Fail-Check "Release zip missing: $zipPath"
    } else {
        $zipInfo = & $PythonExe -c "
import hashlib, sys, zipfile
from pathlib import Path
zp = Path(sys.argv[1])
data = zp.read_bytes()
sha = hashlib.sha256(data).hexdigest().upper()
with zipfile.ZipFile(zp) as zf:
    names = zf.namelist()
    zip_readme = zf.read('README.md')
repo_readme = Path('README.md').read_bytes()
print(f'{len(data)}|{len(names)}|{sha}|{int(zip_readme == repo_readme)}')
" $zipPath
        if ($LASTEXITCODE -ne 0 -or -not $zipInfo) {
            Fail-Check "Failed to inspect release zip: $zipPath"
        } else {
            $parts = $zipInfo.Trim().Split("|")
            $zipSize = $parts[0]
            $zipEntries = $parts[1]
            $zipSha = $parts[2]
            $readmeMatch = ($parts[3] -eq "1")
            Write-Host "Zip: $zipSize bytes / $zipEntries entries / SHA-256 $zipSha"
            if (-not $readmeMatch) {
                Fail-Check "README.md inside $zipPath does not match repository README.md (re-run build.ps1)"
            }
            if (-not $SkipDocShaCheck) {
                foreach ($doc in @("process.md", "AGENTS.md")) {
                    $docPath = Join-Path $Root $doc
                    if ((Test-Path $docPath) -and -not (Read-Utf8Text $docPath).Contains($zipSha)) {
                        Fail-Check "$doc does not contain release SHA-256 ($zipSha)"
                    }
                }
            }
        }
    }

    $exePath = Join-Path $Root "dist\MinecraftLauncher\MinecraftLauncher.exe"
    if (-not (Test-Path $exePath)) {
        Fail-Check "Built exe missing: $exePath"
    } else {
        $tmpAppData = Join-Path $env:TEMP ("mc-preflight-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Force -Path $tmpAppData | Out-Null
        $proc = $null
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = (Resolve-Path $exePath).Path
            $psi.UseShellExecute = $false
            $psi.EnvironmentVariables["APPDATA"] = $tmpAppData
            $proc = [System.Diagnostics.Process]::Start($psi)
            if (-not ("PreflightWin32" -as [type])) {
                Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class PreflightWin32 {
    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    public static string FindVisibleTitle(int pid, string expected) {
        string found = "";
        EnumWindows((hWnd, lParam) => {
            uint wp;
            GetWindowThreadProcessId(hWnd, out wp);
            if (wp == (uint)pid && IsWindowVisible(hWnd)) {
                var sb = new StringBuilder(256);
                GetWindowText(hWnd, sb, sb.Capacity);
                string t = sb.ToString();
                if (!string.IsNullOrEmpty(t)) {
                    found = t;
                    if (t == expected) return false;
                }
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }
}
"@
            }
            $expectedTitle = "Minecraft Launcher $Version"
            $title = ""
            $responding = $false
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 250
                $proc.Refresh()
                if ($proc.HasExited) { break }
                $candidate = $proc.MainWindowTitle
                if (-not $candidate) {
                    $candidate = [PreflightWin32]::FindVisibleTitle($proc.Id, $expectedTitle)
                }
                if ($candidate) {
                    $title = $candidate
                    $responding = $proc.Responding
                    if ($title -eq $expectedTitle) { break }
                }
            }
            if ($proc.HasExited) {
                Fail-Check "Exe exited early during smoke test (exit code $($proc.ExitCode))"
            } elseif ($title -ne $expectedTitle) {
                Fail-Check "Exe window title mismatch: expected '$expectedTitle', got '$title'"
            } elseif (-not $responding) {
                Fail-Check "Exe window is not responding"
            } else {
                Write-Host "Exe smoke: '$title' (Responding=$responding)"
            }
        } finally {
            if ($proc -ne $null -and -not $proc.HasExited) {
                $null = $proc.CloseMainWindow()
                if (-not $proc.WaitForExit(4000)) {
                    $proc.Kill()
                }
            }
            Remove-Item -LiteralPath $tmpAppData -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($failures.Count -gt 0) {
    Write-Host "Preflight failed with $($failures.Count) issue(s)." -ForegroundColor Red
    exit 1
}
Write-Host "Preflight OK." -ForegroundColor Green
exit 0
