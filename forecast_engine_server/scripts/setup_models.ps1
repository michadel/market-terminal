param(
    [switch]$CpuOnly,
    [string[]]$Only = @(),
    [switch]$Force
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$EngineRoot = Split-Path -Parent $PSScriptRoot
Push-Location $EngineRoot
try {
    $CanonicalOrder = @("gateway", "trainable", "kronos", "autogluon")

    $Requested = @()
    foreach ($item in $Only) {
        if (-not [string]::IsNullOrWhiteSpace($item)) {
            foreach ($part in ($item -split ",")) {
                $trimmed = $part.Trim().ToLowerInvariant()
                if ($trimmed.Length -gt 0) {
                    if ($CanonicalOrder -notcontains $trimmed) {
                        Write-Error "Unknown environment '$trimmed'. Valid environments: $($CanonicalOrder -join ', ')"
                        exit 1
                    }
                    if ($Requested -notcontains $trimmed) {
                        $Requested += $trimmed
                    }
                }
            }
        }
    }

    $TargetEnvs = @()
    if ($Requested.Count -gt 0) {
        foreach ($c in $CanonicalOrder) {
            if ($Requested -contains $c) {
                $TargetEnvs += $c
            }
        }
    } else {
        $TargetEnvs = $CanonicalOrder
    }

    $HasUv = [bool](Get-Command uv -ErrorAction SilentlyContinue)
    if ($HasUv) {
        Write-Host "[setup_models] Using uv for environment provisioning."
    } else {
        $HasPython = [bool](Get-Command python -ErrorAction SilentlyContinue)
        if (-not $HasPython) {
            Write-Error "Neither 'uv' nor 'python' was found in PATH. Install uv (https://docs.astral.sh/uv/) or Python 3.10+."
            exit 1
        }
        Write-Host "[setup_models] 'uv' not found; falling back to 'python -m venv' + 'pip'."
    }

    # Clone shiyu-coder/Kronos into third_party/Kronos if needed
    New-Item -ItemType Directory -Force -Path ".\third_party" | Out-Null
    if (-not (Test-Path ".\third_party\Kronos\model\kronos.py")) {
        Write-Host "[setup_models] Cloning shiyu-coder/Kronos into third_party/Kronos..."
        & git clone --depth 1 https://github.com/shiyu-coder/Kronos.git .\third_party\Kronos
        if ($LASTEXITCODE -ne 0) { throw "Failed to clone shiyu-coder/Kronos" }
    }

    $HasCommonPkg = Test-Path ".\workers\common\pyproject.toml"
    $GpuEnvs = @("trainable", "kronos")

    function Get-SmokeImports([string]$EnvName, [bool]$IncludeCommon) {
        if ($EnvName -eq "gateway") {
            $mods = "fastapi, duckdb, pytz, yaml, yfinance, ccxt, ta, pynvml, httpx, pydantic"
        } elseif ($EnvName -eq "trainable") {
            $mods = "fastapi, pydantic, httpx, numpy, torch, neuralforecast, darts"
        } elseif ($EnvName -eq "kronos") {
            $mods = "fastapi, pydantic, httpx, numpy, torch, einops, safetensors, huggingface_hub"
        } elseif ($EnvName -eq "autogluon") {
            $mods = "fastapi, pydantic, httpx, numpy, pandas, scipy, lightgbm, catboost, xgboost, autogluon.tabular"
        } else {
            $mods = "fastapi, pydantic, httpx, numpy"
        }
        if ($IncludeCommon) {
            $mods = "$mods, workers.common.umac_schema"
        }
        return $mods
    }

    function Install-Requirements([string]$VenvPython, [string]$EnvName, [string]$Manifest) {
        $isGpu = $GpuEnvs -contains $EnvName
        if ($HasUv) {
            if ($isGpu) {
                $backend = if ($CpuOnly) { "cpu" } else { "cu126" }
                & uv pip install --python $VenvPython --torch-backend=$backend -r $Manifest
            } else {
                & uv pip install --python $VenvPython -r $Manifest
            }
            if ($LASTEXITCODE -ne 0) { throw "uv pip install failed for $Manifest" }
        } else {
            & $VenvPython -m pip install --upgrade pip
            if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed for $VenvPython" }

            if ($isGpu -and $CpuOnly) {
                $tempReq = Join-Path $env:TEMP "setup_models_$EnvName.requirements.txt"
                Get-Content $Manifest | Where-Object { $_ -notmatch "download\.pytorch\.org/whl/cu126" } | Set-Content -Path $tempReq -Encoding UTF8
                & $VenvPython -m pip install --extra-index-url https://download.pytorch.org/whl/cpu -r $tempReq
                $rc = $LASTEXITCODE
                Remove-Item -Force $tempReq -ErrorAction SilentlyContinue
                if ($rc -ne 0) { throw "pip install (-CpuOnly) failed for $Manifest" }
            } else {
                & $VenvPython -m pip install -r $Manifest
                if ($LASTEXITCODE -ne 0) { throw "pip install failed for $Manifest" }
            }
        }
    }

    function Install-Common([string]$VenvPython) {
        if ($HasUv) {
            & uv pip install --python $VenvPython -e .\workers\common
        } else {
            & $VenvPython -m pip install --no-build-isolation -e .\workers\common
        }
        if ($LASTEXITCODE -ne 0) { throw "Editable install of ./workers/common failed for $VenvPython" }
    }

    foreach ($envName in $TargetEnvs) {
        $venvDir = ".venv-$envName"
        $venvPython = Join-Path $venvDir "Scripts\python.exe"
        $manifest = "envs/$envName.requirements.txt"
        $smokeMods = Get-SmokeImports -EnvName $envName -IncludeCommon $HasCommonPkg

        if ($Force -and (Test-Path $venvDir)) {
            Write-Host "[setup_models] -Force specified: removing existing $venvDir..."
            Remove-Item -Recurse -Force $venvDir
        }

        if ((-not $Force) -and (Test-Path $venvPython)) {
            $baseMods = Get-SmokeImports -EnvName $envName -IncludeCommon $false
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            & $venvPython -c "import $baseMods" *> $null
            $baseOk = ($LASTEXITCODE -eq 0)
            if ($baseOk) {
                if ($HasCommonPkg) {
                    & $venvPython -c "import workers.common.umac_schema" *> $null
                    if ($LASTEXITCODE -ne 0) {
                        $ErrorActionPreference = $prevEap
                        Write-Host "[setup_models] Installing editable ./workers/common into existing $venvDir..."
                        Install-Common -VenvPython $venvPython
                        $ErrorActionPreference = "Continue"
                    }
                }
                & $venvPython -c "import $smokeMods" *> $null
                $allOk = ($LASTEXITCODE -eq 0)
                $ErrorActionPreference = $prevEap
                if ($allOk) {
                    Write-Host "[setup_models] Reusing valid $venvDir"
                    continue
                }
            } else {
                $ErrorActionPreference = $prevEap
            }
        }

        Write-Host "[setup_models] Provisioning $venvDir (CpuOnly=$CpuOnly)..."
        if ($HasUv) {
            & uv venv $venvDir --allow-existing --python 3.12
            if ($LASTEXITCODE -ne 0) { throw "uv venv failed for $venvDir" }
        } else {
            & python -m venv $venvDir
            if ($LASTEXITCODE -ne 0) { throw "python -m venv failed for $venvDir" }
        }

        Install-Requirements -VenvPython $venvPython -EnvName $envName -Manifest $manifest
        if ($HasCommonPkg) {
            Install-Common -VenvPython $venvPython
        }

        & $venvPython -c "import $smokeMods; print('[setup_models] Verified imports for $venvDir')"
        if ($LASTEXITCODE -ne 0) {
            throw "Import smoke check failed for $venvDir ($smokeMods)"
        }
    }

    Write-Host "[setup_models] Completed successfully for: $($TargetEnvs -join ', ')"
} finally {
    Pop-Location
}
