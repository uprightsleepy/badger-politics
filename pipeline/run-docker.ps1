# Local Docker Desktop only. CI is the default and never mounts the private seed.
param(
    [ValidateSet('ci', 'verify-seed', 'run', 'resume', 'report', 'finance', 'legistar', 'resume-legistar', 'collect-available', 'build-local', 'build-state')]
    [string]$Mode = 'ci',
    [ValidatePattern('^[0-9]+$')]
    [string]$RunId,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*$')]
    [string]$Volume = 'badger-politics-nightly'
)

$ErrorActionPreference = 'Stop'
$continuations = @('resume-legistar', 'collect-available', 'build-local', 'build-state')
$explicitVolume = $PSBoundParameters.ContainsKey('Volume')
if ($explicitVolume -and $Mode -notin (@('run','resume','report','finance') + $continuations)) {
    throw 'Use -Volume only for a mode that reads or writes local nightly state.'
}
if (($Mode -eq 'resume' -or $Mode -in $continuations) -and !$RunId) { throw "Use -RunId with -Mode $Mode." }
if ($RunId -and $Mode -notin 'resume', 'finance' -and $Mode -notin $continuations) { throw 'Unexpected -RunId for this mode.' }
$repo = Split-Path -Parent $PSScriptRoot
$vendor = 'pipeline/vendor/openstates-scrapers'
$image = 'badger-politics-local:dev'
. "$PSScriptRoot/local-worker.ps1"
$worker = $null
$keepStage = $false
$workerLogs = Join-Path $repo '.private/nightly-worker-logs'
if ($Mode -eq 'ci') {
    & "$PSScriptRoot/tests/test_local_worker_host.ps1"
    & "$PSScriptRoot/tests/test_local_volume_host.ps1"
}

function Invoke-BadgerCommand($Program) {
    & $Program @args
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

$engine = Invoke-BadgerCommand docker --context desktop-linux version --format '{{.Server.Os}}'
if ($engine -ne 'linux') { throw 'Start Docker Desktop in Linux container mode.' }

if ($Mode -eq 'report' -or $Mode -in $continuations -or $explicitVolume) {
    # Check first so a missing volume isn't replaced with a new, empty one.
    Invoke-BadgerCommand docker --context desktop-linux volume inspect $volume --format '{{.Name}}' | Out-Null
}
if ($Mode -eq 'report') {
    $readReport = @'
import json
from pathlib import Path
folder = Path('/state/parser-state/checkpoints/policies')
latest = max(folder.glob('*/[01].json'), default=None)
if latest is None:
    raise SystemExit('No saved policy check found.')
print('Latest local policy check', latest.parent.name)
if latest.name == '0.json':
    raise SystemExit('Policy check pending or interrupted.')
sources = json.loads(latest.read_text())['sources']
for host, entry in sources.items():
    if entry['state'] == 'blocked':
        print(host, entry['reason'])
if not any(entry['state'] == 'blocked' for entry in sources.values()):
    print('No blocked sources in this saved report.')
'@
    Invoke-BadgerCommand docker --context desktop-linux run --rm --pull=never --network=none --read-only `
        --mount "type=volume,source=$volume,target=/state,readonly" --entrypoint python3 $image -c $readReport
    return
}

$temp = [IO.Path]::GetTempPath()
$id = 'bp-' + [guid]::NewGuid().ToString('N').Substring(0, 16)
$work = (New-Item -ItemType Directory -Path (Join-Path $temp $id)).FullName
try {
    $context = (New-Item -ItemType Directory -Path "$work/build").FullName
    $targetStage = 'tools'
    if ($Mode -in 'build-local', 'build-state') {
        if ($Mode -eq 'build-local') {
            $history = Join-Path $repo '.private/deploy-failed.sqlite'
            if (!(Test-Path -LiteralPath $history -PathType Leaf)) { throw 'Missing private September 15 database.' }
        }
        $targetStage = 'offline'
        $image = 'badger-politics-local:offline'
        Copy-Item -LiteralPath "$PSScriptRoot/pyproject.toml", "$PSScriptRoot/uv.lock" -Destination $context
    }
    Invoke-BadgerCommand docker --context desktop-linux build --target $targetStage --tag $image --file "$PSScriptRoot/Dockerfile.local" $context

    # Mirror history for Gitleaks, then overlay tracked and unignored working files.
    # Never expose the original checkout, its Git config or ignored credentials.
    $stage = (New-Item -ItemType Directory -Path "$work/repo").FullName
    Invoke-BadgerCommand git -C $repo bundle create "$work/project.bundle" --all
    Invoke-BadgerCommand git clone --quiet --mirror "$work/project.bundle" "$stage/.git"
    Invoke-BadgerCommand git "--git-dir=$stage/.git" config core.bare false
    Invoke-BadgerCommand git -C $stage read-tree HEAD
    $files = Invoke-BadgerCommand git -C $repo -c core.quotepath=false ls-files --cached --others --exclude-standard
    foreach ($file in $files) {
        $source = Join-Path $repo $file
        $target = Join-Path $stage $file
        if ($file -eq $vendor) {
            [void][IO.Directory]::CreateDirectory($target)
            continue
        }
        if ((Get-Item -Force -LiteralPath $source).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Refusing to follow a link in the checkout: $file"
        }
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
        [IO.File]::Copy($source, $target)
    }

    $options = @('--init', '--mount', "type=bind,source=$stage,target=/repo,readonly")
    $action = @("--$Mode")
    if ($Mode -in 'verify-seed', 'run', 'resume', 'finance') {
        $seed = Join-Path $repo '.private/nightly-seed'
        [void][IO.Directory]::CreateDirectory("$stage/.private/nightly-seed")
        $options += @('--mount', "type=bind,source=$seed,target=/repo/.private/nightly-seed,readonly")
    }
    if ($Mode -in 'run', 'resume', 'finance' -or $Mode -in $continuations) {
        Invoke-BadgerCommand git -C "$repo/$vendor" bundle create "$work/vendor.bundle" --all
        Invoke-BadgerCommand git -c core.longpaths=true clone --quiet --no-checkout "$work/vendor.bundle" "$stage/$vendor"
        if ($Mode -in 'build-local', 'build-state') {
            $outputDir = (New-Item -ItemType Directory -Path "$repo/.private/nightly-builds/$RunId-$id").FullName
            Write-Host "Private database and logs in $outputDir"
            $stateMount = "type=volume,source=$volume,target=/state"
            if ($Mode -eq 'build-local') {
                $stateMount += ',readonly'
                $options += @('--mount', "type=bind,source=$history,target=/history.sqlite,readonly")
            }
            $options += @('--network=none', '--pull=never', '--mount', $stateMount,
                '--mount', "type=bind,source=$outputDir,target=/out")
        } else {
            $options += @('--mount', "type=volume,source=$volume,target=/home/node/.local/state/badger-politics")
        }
        if ($Mode -eq 'resume') { $action = @('--resume-run', $RunId) }
        if (($Mode -eq 'finance' -or $Mode -in $continuations) -and $RunId) { $action += $RunId }
    }
    $managed = $Mode -in 'run', 'resume', 'finance', 'resume-legistar', 'collect-available', 'build-state'
    if ($managed) {
        $stateTarget = '/home/node/.local/state/badger-politics'
        if ($Mode -eq 'build-state') { $stateTarget = '/state' }
        if ($Mode -in 'run', 'finance') {
            Invoke-BadgerCommand docker --context desktop-linux volume create $volume | Out-Null
        }
        $keepStage = $true
        $worker = New-LocalWorker $stage $image $volume $stateTarget $workerLogs $options $action
        Invoke-BadgerCommand docker --context desktop-linux start --attach $worker.container
        $exitCode = Invoke-BadgerCommand docker --context desktop-linux wait $worker.container
        if ($exitCode -ne '0') { throw "Local worker failed with exit code $exitCode" }
    } else {
        Invoke-BadgerCommand docker --context desktop-linux run --rm @options $image @action
    }
} finally {
    if ($worker) { $keepStage = -not (Complete-LocalWorker $stage $image $volume $worker $workerLogs) }
    if ($keepStage) {
        Write-Host "Preserved local worker staging for recovery: $work"
    } else {
        $actual = (Resolve-Path -LiteralPath $work).ProviderPath
        if ($actual -ne [IO.Path]::GetFullPath((Join-Path $temp $id))) { throw 'Unexpected staging path' }
        Remove-Item -LiteralPath $actual -Recurse -Force
    }
}
