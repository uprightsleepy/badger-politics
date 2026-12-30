# Host-side Docker verification. Workers never receive the Docker socket.
function Invoke-LocalDocker {
    & docker --context desktop-linux @args
    if ($LASTEXITCODE -ne 0) { throw "Local Docker command failed; worker evidence preserved ($LASTEXITCODE)." }
}

function Invoke-LocalWorkerState {
    param($Source, $Image, $Volume, $Action, [string[]]$Values = @(), $ProofFile, [switch]$Raw)
    $access = "type=volume,source=$Volume,target=/state"
    if ($Action -in 'candidate', 'owns') { $access += ',readonly' }
    $helper = @('run', '--rm', '--pull=never', '--network=none', '--read-only',
        '--mount', $access, '--mount', "type=bind,source=$Source,target=/repo,readonly",
        '--env', 'PYTHONDONTWRITEBYTECODE=1')
    if ($ProofFile) { $helper += @('--mount', "type=bind,source=$ProofFile,target=/proof.json,readonly") }
    $helper += @('--entrypoint', 'python3', $Image, '/repo/pipeline/nightly/local_worker.py',
        $Action, '--store', '/state') + $Values
    if ($ProofFile) { $helper += @('--proof', '/proof.json') }
    $json = (Invoke-LocalDocker @helper) -join "`n"
    if ($Raw) { return $json }
    $json | ConvertFrom-Json
}

function Get-LocalWorkerContainer {
    param([string]$Container)
    if ($Container -notmatch '^[a-f0-9]{64}$') { throw 'Invalid immutable Docker container ID.' }
    # Unlike inspect errors, an empty successful listing is authoritative absence.
    $found = @(Invoke-LocalDocker container ls --all --no-trunc --filter "id=$Container" --format '{{.ID}}')
    if ($found.Count -eq 0) { return $null }
    if ($found.Count -ne 1 -or $found[0] -ne $Container) { throw 'Ambiguous Docker worker identity.' }
    $inspection = @(Invoke-LocalDocker inspect $Container | ConvertFrom-Json)
    if ($inspection.Count -ne 1 -or $inspection[0].Id -ne $Container) { throw 'Docker inspection changed.' }
    return $inspection[0]
}

function Assert-LocalWorkerContainer {
    param($Inspection, $Worker)
    $mounts = @($Inspection.Mounts | Where-Object { $_.Type -eq 'volume' })
    if ($Inspection.Id -ne $Worker.container -or $Inspection.Name -ne "/$($Worker.name)" -or
        $Inspection.Config.Labels.'badger.nightly.worker' -ne $Worker.token -or
        $Inspection.Config.Labels.'badger.nightly.volume' -ne $Worker.volume -or
        $Inspection.HostConfig.RestartPolicy.Name -ne 'no' -or
        $Inspection.HostConfig.AutoRemove -or $mounts.Count -ne 1 -or
        $mounts[0].Name -ne $Worker.volume -or $mounts[0].Destination -ne $Worker.state_target -or
        -not $mounts[0].RW) { throw 'Docker worker scope mismatch; lock preserved.' }
}

function Save-LocalWorkerLog {
    param($Container, $Token, $LogDirectory)
    [void][IO.Directory]::CreateDirectory($LogDirectory)
    $path = Join-Path $LogDirectory "$Token-$([guid]::NewGuid().ToString('N')).log"
    & docker --context desktop-linux logs $Container *> $path
    if ($LASTEXITCODE -ne 0) { throw 'Cannot preserve stopped worker log; lock preserved.' }
}

function Repair-LocalWorkerLock {
    param($Source, $Image, $Volume, $LogDirectory)
    Invoke-LocalDocker volume inspect $Volume --format '{{.Name}}' | Out-Null
    $engine = Invoke-LocalDocker info --format '{{.ID}}'
    $rawProof = Invoke-LocalWorkerState $Source $Image $Volume 'candidate' -Raw
    $proof = $rawProof | ConvertFrom-Json
    if ($null -eq $proof) { return }
    $worker = $proof.worker
    if ($worker.engine -ne $engine -or $worker.volume -ne $Volume) {
        throw 'Docker engine or volume identity differs; lock preserved.'
    }
    $inspection = Get-LocalWorkerContainer $worker.container
    if ($null -ne $inspection) {
        Assert-LocalWorkerContainer $inspection $worker
        if ($inspection.State.Status -ne 'exited' -or $inspection.State.Running -or
            $inspection.State.Restarting -or $inspection.State.Paused) {
            throw 'Recorded worker is not stopped; lock preserved.'
        }
        Save-LocalWorkerLog $worker.container $worker.token $LogDirectory
        # No force: a concurrent start must prevent removal, never kill a live worker.
        Invoke-LocalDocker container rm $worker.container | Out-Null
    }
    if ($null -ne (Get-LocalWorkerContainer $worker.container) -or
        (Invoke-LocalDocker info --format '{{.ID}}') -ne $engine) {
        throw 'Cannot prove the exact worker absent on the same engine; lock preserved.'
    }
    [void][IO.Directory]::CreateDirectory($LogDirectory)
    $proofPath = Join-Path $LogDirectory "$($worker.token)-$([guid]::NewGuid().ToString('N')).json"
    # PowerShell may coerce ISO timestamps to DateTime; preserve the exact JSON evidence.
    [IO.File]::WriteAllText($proofPath, $rawProof)
    Invoke-LocalWorkerState $Source $Image $Volume 'recover' -ProofFile $proofPath -Values @(
        '--engine', $engine, '--volume', $Volume, '--container', $worker.container) | Out-Null
    Write-Host "Recovered stopped local execution $($proof.owner.execution); checkpoints preserved."
}

function New-LocalWorker {
    param($Source, $Image, $Volume, $StateTarget, $LogDirectory,
          [string[]]$Options, [string[]]$Action)
    Repair-LocalWorkerLock $Source $Image $Volume $LogDirectory
    $engine = Invoke-LocalDocker info --format '{{.ID}}'
    $token = [guid]::NewGuid().ToString('N')
    $name = "badger-nightly-$token"
    $container = Invoke-LocalDocker create @Options --name $name --restart=no `
        --label "badger.nightly.worker=$token" --label "badger.nightly.volume=$Volume" `
        --env "BADGER_LOCAL_WORKER=$token" $Image @Action
    # An unregistered worker cannot acquire a lock, including after a launcher crash here.
    $worker = Invoke-LocalWorkerState $Source $Image $Volume 'register' -Values @(
        '--token', $token, '--container', $container, '--engine', $engine, '--volume', $Volume,
        '--state-target', $StateTarget)
    Assert-LocalWorkerContainer (Get-LocalWorkerContainer $container) $worker
    return $worker
}

function Complete-LocalWorker {
    param($Source, $Image, $Volume, $Worker, $LogDirectory)
    try {
        if ((Invoke-LocalDocker info --format '{{.ID}}') -ne $Worker.engine) { return $false }
        $inspection = Get-LocalWorkerContainer $Worker.container
        if ($null -eq $inspection) {
            return -not (Invoke-LocalWorkerState $Source $Image $Volume 'owns' -Values @('--token', $Worker.token))
        }
        Assert-LocalWorkerContainer $inspection $Worker
        if ($inspection.State.Status -ne 'exited' -or $inspection.State.Running -or
            $inspection.State.Restarting -or $inspection.State.Paused) { return $false }
        if (Invoke-LocalWorkerState $Source $Image $Volume 'owns' -Values @('--token', $Worker.token)) {
            return $false
        }
        Save-LocalWorkerLog $Worker.container $Worker.token $LogDirectory
        Invoke-LocalDocker container rm $Worker.container | Out-Null
        return $true
    } catch {
        Write-Warning 'Worker status is uncertain; preserving container and staged source for recovery.'
        return $false
    }
}
