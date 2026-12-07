param(
    [int]$TimeoutSec = 120,
    [switch]$Detached,
    [switch]$Hold,
    [switch]$Stop
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

if ($Hold -and $Detached) {
    throw "Cannot specify both -Hold and -Detached at the same time."
}

$PlatformRoot = Split-Path -Parent $PSScriptRoot
$EmbeddedRoot = Join-Path $PlatformRoot "forecast_engine"
$SiblingRoot = Join-Path (Split-Path -Parent $PlatformRoot) "price_prediction"
$PricePredRoot = if (-not [string]::IsNullOrWhiteSpace($env:FORECAST_ENGINE_ROOT)) {
    $env:FORECAST_ENGINE_ROOT.Trim()
} elseif (-not [string]::IsNullOrWhiteSpace($env:PRICE_PREDICTION_ROOT)) {
    $env:PRICE_PREDICTION_ROOT.Trim()
} elseif (Test-Path -LiteralPath (Join-Path $EmbeddedRoot ".venv-gateway\Scripts\python.exe")) {
    $EmbeddedRoot
} elseif (Test-Path -LiteralPath (Join-Path $SiblingRoot ".venv-gateway\Scripts\python.exe")) {
    $SiblingRoot
} elseif (Test-Path -LiteralPath $EmbeddedRoot) {
    $EmbeddedRoot
} else {
    $SiblingRoot
}

if (-not (Test-Path -LiteralPath $PricePredRoot)) {
    throw "Cannot find forecast_engine directory at: $PricePredRoot"
}

$Services = @(
    @{ Name = "trainable_worker"; Venv = ".venv-trainable"; App = "workers.trainable_worker.app:app"; Host = "127.0.0.1"; Port = 8002; HealthPath = "/health" },
    @{ Name = "kronos_worker";    Venv = ".venv-kronos";    App = "workers.kronos_worker.app:app";    Host = "127.0.0.1"; Port = 8004; HealthPath = "/health" },
    @{ Name = "autogluon_worker"; Venv = ".venv-autogluon"; App = "workers.autogluon_worker.app:app"; Host = "127.0.0.1"; Port = 8006; HealthPath = "/health" },
    @{ Name = "gateway";          Venv = ".venv-gateway";   App = "gateway.app:app";                  Host = "127.0.0.1"; Port = 8800; HealthPath = "/api/health" }
)

if ($Stop) {
    $TargetPorts = $Services | ForEach-Object { $_.Port }
    $Listeners = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $TargetPorts -contains $_.LocalPort -and $_.OwningProcess -gt 0 }
    if ($null -ne $Listeners) {
        $Pids = $Listeners | Select-Object -ExpandProperty OwningProcess -Unique
        foreach ($procId in $Pids) {
            Write-Host "[start_models] Stopping PID $procId..."
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    } else {
        Write-Host "[start_models] No QuantGlass 4-model services are currently listening."
    }
    return
}

function Test-PortListening {
    param([string]$HostAddr, [int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostAddr, $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(250, $false)) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Initialize-KillOnCloseJob {
    if (-not ("QuantGlassSlimJobObject" -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class QuantGlassSlimJobObject {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(
        IntPtr hJob,
        int infoType,
        ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION lpJobObjectInfo,
        uint cbJobObjectInfoLength
    );

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    private static IntPtr _jobHandle = IntPtr.Zero;

    public static bool EnsureKillOnCloseJob() {
        if (_jobHandle != IntPtr.Zero) return true;
        IntPtr hJob = CreateJobObject(IntPtr.Zero, null);
        if (hJob == IntPtr.Zero) return false;
        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = 0x00002000;
        uint length = (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        if (!SetInformationJobObject(hJob, 9, ref info, length)) {
            return false;
        }
        _jobHandle = hJob;
        return true;
    }

    public static bool AttachProcess(IntPtr processHandle) {
        if (_jobHandle == IntPtr.Zero || processHandle == IntPtr.Zero) return false;
        return AssignProcessToJobObject(_jobHandle, processHandle);
    }
}
"@
    }
    return [QuantGlassSlimJobObject]::EnsureKillOnCloseJob()
}

$SpawnedProcesses = @()
$KeepAliveOnExit = $false

Push-Location -LiteralPath $PricePredRoot
try {
    foreach ($svc in $Services) {
        $py = Join-Path $PricePredRoot (Join-Path $svc.Venv "Scripts\python.exe")
        if (-not (Test-Path -LiteralPath $py)) {
            throw "Missing interpreter $py for $($svc.Name). Run forecast_engine/scripts/setup_models.ps1 first."
        }
    }

    $JobBound = $false
    if ($Hold -and (-not $Detached)) {
        try {
            $JobBound = Initialize-KillOnCloseJob
        } catch {
            $JobBound = $false
        }
    }

    $env:QUANTGLASS_WORKER_MODE = "live"

    foreach ($svc in $Services) {
        if (Test-PortListening -HostAddr $svc.Host -Port $svc.Port) {
            $healthUrl = "http://$($svc.Host):$($svc.Port)$($svc.HealthPath)"
            $alreadyHealthy = $false
            try {
                $response = Invoke-RestMethod -Uri $healthUrl -Method Get -TimeoutSec 2
                $alreadyHealthy = $response.status -eq "ok"
            } catch {}
            if ($alreadyHealthy) {
                Write-Host "[start_models] Skipping $($svc.Name) — already healthy on port $($svc.Port)."
                continue
            }
            throw "Port $($svc.Port) is already in use, but $($svc.Name) failed its health check at $healthUrl."
        }

        $pyExe = Join-Path $PricePredRoot (Join-Path $svc.Venv "Scripts\python.exe")
        $proc = Start-Process -FilePath $pyExe -WorkingDirectory $PricePredRoot -ArgumentList @(
            "-m", "uvicorn", $svc.App, "--host", $svc.Host, "--port", $svc.Port.ToString()
        ) -PassThru -WindowStyle Hidden

        if ($JobBound) {
            try {
                [void][QuantGlassSlimJobObject]::AttachProcess($proc.Handle)
            } catch {
                # Fallback to finally Stop-Process cleanup
            }
        }

        $SpawnedProcesses += [PSCustomObject]@{
            Name    = $svc.Name
            Port    = $svc.Port
            Process = $proc
        }
        Write-Host "[start_models] Started $($svc.Name) (PID $($proc.Id)) on http://$($svc.Host):$($svc.Port)"
    }

    $Deadline = (Get-Date).AddSeconds($TimeoutSec)
    foreach ($svc in $Services) {
        $url = "http://$($svc.Host):$($svc.Port)$($svc.HealthPath)"
        $procEntry = $SpawnedProcesses | Where-Object { $_.Name -eq $svc.Name } | Select-Object -First 1
        $healthy = $false
        while ((Get-Date) -lt $Deadline) {
            if ($null -ne $procEntry -and $procEntry.Process.HasExited) {
                throw "Service $($svc.Name) (PID $($procEntry.Process.Id)) exited unexpectedly with code $($procEntry.Process.ExitCode)."
            }
            try {
                $resp = Invoke-RestMethod -Uri $url -Method Get -TimeoutSec 2
                if ($resp.status -eq "ok") {
                    $healthy = $true
                    break
                }
            } catch {
                Start-Sleep -Milliseconds 300
            }
        }
        if (-not $healthy) {
            throw "Service $($svc.Name) failed health check at $url within ${TimeoutSec}s."
        }
        Write-Host "[start_models] HEALTH OK: $($svc.Name) ($url)"
    }

    if ($Detached -or (-not $Hold)) {
        $KeepAliveOnExit = $true
        $PidList = ($SpawnedProcesses | ForEach-Object { $_.Process.Id }) -join ", "
        Write-Host "[start_models] QuantGlass 4-model stack ready on http://127.0.0.1:8800 (workers 8002, 8004, 8006)."
        if ($PidList) {
            Write-Host "[start_models] Spawned PIDs: $PidList"
        }
        return
    }

    try {
        $Host.UI.RawUI.WindowTitle = "QuantGlass 4-Model Engine (8800 / 8002 / 8004 / 8006)"
    } catch {}

    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "QuantGlass 4-Model Engine Running (Gateway :8800 + Workers :8002/:8004/:8006)" -ForegroundColor Green
    Write-Host "Press Q, Ctrl+C, or close this window to stop spawned services." -ForegroundColor Gray
    Write-Host "============================================================" -ForegroundColor Cyan

    while ($true) {
        try {
            if ((-not [Console]::IsInputRedirected) -and [Console]::KeyAvailable) {
                $key = [Console]::ReadKey($true)
                if ($key.Key -eq [ConsoleKey]::Q) {
                    Write-Host "`n[start_models] Shutting down spawned services..." -ForegroundColor Yellow
                    break
                }
            }
        } catch {}

        foreach ($entry in $SpawnedProcesses) {
            if ($entry.Process.HasExited) {
                throw "Service $($entry.Name) (PID $($entry.Process.Id), port $($entry.Port)) exited unexpectedly with code $($entry.Process.ExitCode)."
            }
        }
        Start-Sleep -Milliseconds 500
    }
} finally {
    if (-not $KeepAliveOnExit) {
        if ($SpawnedProcesses.Count -gt 0) {
            Write-Host "[start_models] Stopping spawned services..."
        }
        foreach ($entry in $SpawnedProcesses) {
            $p = $entry.Process
            if ($null -ne $p -and (-not $p.HasExited)) {
                Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Pop-Location
}
