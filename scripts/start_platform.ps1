param(
    [int]$Port = 4173,
    [int]$TimeoutSec = 20,
    [switch]$NoBrowser,
    [switch]$NoModels,
    [switch]$Detached
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {}

$PlatformRoot = Split-Path -Parent $PSScriptRoot
$ServerScript = Join-Path $PlatformRoot "server.py"
if (-not (Test-Path -LiteralPath $ServerScript)) {
    throw "Cannot find server.py at: $ServerScript"
}

function Resolve-PythonCommand {
    foreach ($cmdName in @("python", "py")) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $cmd) {
            return $cmd.Source
        }
    }
    Write-Host ""
    Write-Host "[Market Terminal] 找不到 Python 3.10+ 執行環境。" -ForegroundColor Red
    Write-Host "請先安裝 Python 3.10 以上版本（安裝時請勾選 'Add python.exe to PATH'）：" -ForegroundColor Yellow
    Write-Host "  官方下載頁：https://www.python.org/downloads/" -ForegroundColor Cyan

    $winget = Get-Command "winget" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $winget) {
        Write-Host "  或於 PowerShell 執行單行安裝：winget install -e --id Python.Python.3.12" -ForegroundColor Cyan
        if (-not [Console]::IsInputRedirected) {
            $ans = Read-Host "是否立即使用 winget 自動安裝 Python 3.12？(Y/N)"
            if ($ans -match "^[Yy]$") {
                & winget install -e --id Python.Python.3.12
                $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
                foreach ($cmdName in @("python", "py")) {
                    $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue | Select-Object -First 1
                    if ($null -ne $cmd) {
                        return $cmd.Source
                    }
                }
                Write-Host "[Market Terminal] 安裝完成，請關閉此視窗並重新雙擊 start.bat。" -ForegroundColor Yellow
            }
        }
    }
    throw "Python 3.10+ not found in PATH."
}

function Resolve-ForecastEngineRoot {
    foreach ($envKey in @("FORECAST_ENGINE_ROOT", "PRICE_PREDICTION_ROOT")) {
        $val = [Environment]::GetEnvironmentVariable($envKey)
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            return $val.Trim()
        }
    }
    $embedded = Join-Path $PlatformRoot "forecast_engine"
    $sibling = Join-Path (Split-Path -Parent $PlatformRoot) "price_prediction"
    if (Test-Path -LiteralPath (Join-Path $embedded ".venv-gateway\Scripts\python.exe")) {
        return $embedded
    }
    if (Test-Path -LiteralPath (Join-Path $sibling ".venv-gateway\Scripts\python.exe")) {
        return $sibling
    }
    if (Test-Path -LiteralPath $embedded) {
        return $embedded
    }
    return $sibling
}

function Test-ServerHealth {
    param([int]$TargetPort)
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$TargetPort/api/health" -Method Get -TimeoutSec 2
        return ($null -ne $resp -and $resp.ok -eq $true)
    } catch {
        return $false
    }
}

function Stop-ListenersOnPorts {
    param([int[]]$TargetPorts)
    if (-not $TargetPorts -or $TargetPorts.Count -eq 0) { return }
    $Listeners = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $TargetPorts -contains $_.LocalPort -and $_.OwningProcess -gt 0 }
    if ($null -eq $Listeners) { return }
    $Pids = $Listeners | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($procId in $Pids) {
        if ($procId -eq $PID) { continue }
        Write-Host "[start_platform] Stopping listener PID $procId..."
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    }
}

function Initialize-KillOnCloseJob {
    if (-not ("MarketTerminalJobObject" -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class MarketTerminalJobObject {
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
    return [MarketTerminalJobObject]::EnsureKillOnCloseJob()
}

$SpawnedProc = $null
$KeepAliveOnExit = [bool]$Detached

try {
    $env:PYTHONUTF8 = "1"
    $env:PYTHONUNBUFFERED = "1"

    $JobBound = $false
    if (-not $Detached) {
        try {
            $JobBound = Initialize-KillOnCloseJob
        } catch {
            $JobBound = $false
        }
    }

    # Stop any stale server on $Port so restarts always run the latest server.py
    Stop-ListenersOnPorts -TargetPorts @($Port)
    Start-Sleep -Milliseconds 200

    $PyExe = Resolve-PythonCommand
    $PyArgs = @("`"$ServerScript`"", "--port", $Port.ToString())
    if ($NoModels) {
        $PyArgs += "--no-models"
    }
    if ((Split-Path -Leaf $PyExe) -ieq "py.exe") {
        $PyArgs = @("-3") + $PyArgs
    }

    $SpawnedProc = Start-Process -FilePath $PyExe `
        -ArgumentList $PyArgs `
        -WorkingDirectory $PlatformRoot `
        -NoNewWindow `
        -PassThru

    if ($JobBound) {
        try {
            [void][MarketTerminalJobObject]::AttachProcess($SpawnedProc.Handle)
        } catch {
            # Fallback to finally cleanup
        }
    }

    Write-Host "[start_platform] Starting server.py (PID $($SpawnedProc.Id)) on port $Port..."

    $Deadline = (Get-Date).AddSeconds($TimeoutSec)
    $Ready = $false
    while ((Get-Date) -lt $Deadline) {
        if ($SpawnedProc.HasExited) {
            throw "server.py exited unexpectedly (code $($SpawnedProc.ExitCode))."
        }
        if (Test-ServerHealth -TargetPort $Port) {
            $Ready = $true
            break
        }
        Start-Sleep -Milliseconds 250
    }

    if (-not $Ready) {
        throw "server.py failed health check on http://127.0.0.1:$Port/api/health within ${TimeoutSec}s."
    }
    Write-Host "[start_platform] Server ready: http://localhost:$Port"

    if (-not $NoBrowser) {
        $Url = "http://localhost:$Port"
        Write-Host "[start_platform] Opening $Url in browser..."
        Start-Process $Url | Out-Null
    }

    if (-not $NoModels) {
        $ForecastRoot = Resolve-ForecastEngineRoot
        $GatewayVenvPy = Join-Path $ForecastRoot ".venv-gateway\Scripts\python.exe"
        if (Test-Path -LiteralPath $GatewayVenvPy) {
            try {
                $qgResp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/qg/start" -Method Post -TimeoutSec 5
                Write-Host "[start_platform] QuantGlass 4-model warmup triggered ($($qgResp.status))."
            } catch {
                Write-Host "[start_platform] QuantGlass warmup skipped or unavailable: $($_.Exception.Message)"
            }
        }
    }

    if ($Detached) {
        Write-Host "[start_platform] Done (detached PID $($SpawnedProc.Id))."
        return
    }

    try {
        $Host.UI.RawUI.WindowTitle = "Market Terminal - Running (http://localhost:$Port | Close window to stop all services)"
    } catch {}

    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "Market Terminal running: http://localhost:$Port" -ForegroundColor Green
    Write-Host "Press Q, Ctrl+C, or close this window to stop all services." -ForegroundColor Gray
    Write-Host "============================================================" -ForegroundColor Cyan

    while ($true) {
        try {
            if ((-not [Console]::IsInputRedirected) -and [Console]::KeyAvailable) {
                $key = [Console]::ReadKey($true)
                if ($key.Key -eq [ConsoleKey]::Q) {
                    Write-Host "`n[start_platform] Shutting down all services..." -ForegroundColor Yellow
                    break
                }
            }
        } catch {}

        if ($SpawnedProc.HasExited) {
            if ($SpawnedProc.ExitCode -eq 0) {
                Write-Host "`n[start_platform] server.py exited normally." -ForegroundColor Yellow
                break
            }
            throw "server.py (PID $($SpawnedProc.Id)) exited unexpectedly with code $($SpawnedProc.ExitCode)."
        }
        Start-Sleep -Milliseconds 500
    }
} finally {
    if (-not $KeepAliveOnExit) {
        if ($null -ne $SpawnedProc -and (-not $SpawnedProc.HasExited)) {
            Write-Host "[start_platform] Stopping server.py (PID $($SpawnedProc.Id))..."
            Stop-Process -Id $SpawnedProc.Id -Force -ErrorAction SilentlyContinue
        }
        Stop-ListenersOnPorts -TargetPorts @($Port, 8800, 8002, 8004, 8006)
    }
}
