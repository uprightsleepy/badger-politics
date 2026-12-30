# Standalone host boundary tests; every Docker call is replaced locally, no daemon needed.
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'local-worker.ps1')
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('badger-worker-test-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($testRoot)
$stamp = '2026-12-23T21:15:44.123456+00:00'
$worker = @{token=('a'*32); container=('b'*64); engine='engine-1'; volume='fixture-volume';
 state_target='/state'; name=('badger-nightly-' + ('a'*32)); version=1}
$proof = @{owner=@{execution='123-1';run_id='123';revision=('c'*40);acquired_at=$stamp};
 generation='123456789';worker=$worker}

function Save-LocalWorkerLog { $script:savedLog = $true }
function Invoke-LocalDocker {
    if ($args[0] -eq 'volume') { return 'fixture-volume' }
    if ($args[0] -eq 'info') {
        if ($script:scenario -eq 'foreign-engine') { return 'other-engine' }
        return 'engine-1'
    }
    if ($args[0] -eq 'run') {
        if ($args -contains 'candidate') { return ($proof | ConvertTo-Json -Depth 12) }
        if ($args -contains 'owns') {
            if ($script:scenario -eq 'ownership-unavailable') { throw 'Ownership query unavailable' }
            if ($script:scenario -eq 'absent-owned') { return 'true' }
            return 'false'
        }
        if ($args -contains 'recover') {
            if ($script:present) { throw 'Recovery attempted while container remains' }
            $mount = @($args | Where-Object { $_ -like 'type=bind,*target=/proof.json,readonly' })[0]
            $path = $mount.Substring('type=bind,source='.Length).Replace(',target=/proof.json,readonly','')
            $raw = [IO.File]::ReadAllText($path)
            $actual = [regex]::Match($raw, '"acquired_at"\s*:\s*"([^"]+)"').Groups[1].Value
            if ($actual -ne $stamp) { throw 'Recovery JSON changed the exact owner timestamp' }
            $script:recovered = $true
            return '{"recovered":true}'
        }
        throw 'Unexpected helper action'
    }
    if ($args[0] -eq 'container' -and $args[1] -eq 'ls') {
        if ($script:scenario -eq 'unavailable') { throw 'Docker query unavailable' }
        if ($script:present) { return $worker.container }
        return
    }
    if ($args[0] -eq 'inspect') {
        $status = 'exited'
        if ($script:scenario -in 'running','paused','restarting') { $status=$script:scenario }
        $label = $worker.token
        if ($script:scenario -eq 'wrong-label') { $label='other' }
        return (@(@{Id=$worker.container;Name=('/'+$worker.name);
          Config=@{Labels=@{'badger.nightly.worker'=$label;'badger.nightly.volume'=$worker.volume}};
          HostConfig=@{RestartPolicy=@{Name='no'};AutoRemove=$false};
          Mounts=@(@{Type='volume';Name=$worker.volume;Destination='/state';RW=$true});
          State=@{Status=$status;Running=($status -eq 'running');Paused=($status -eq 'paused');
                  Restarting=($status -eq 'restarting')}}) | ConvertTo-Json -Depth 12)
    }
    if ($args[0] -eq 'container' -and $args[1] -eq 'rm') {
        if ($args.Count -ne 3 -or $args[2] -ne $worker.container -or -not $script:savedLog) {
            throw 'Unsafe removal command or missing log'
        }
        if ($script:scenario -eq 'restart-race') { throw 'Container restarted before removal' }
        $script:removed = $true
        $script:present = $false
        return $worker.container
    }
    throw "Unexpected Docker command: $args"
}

try {
    $passed=0
    foreach ($case in @('stopped','already-absent','running','paused','restarting','foreign-engine',
                       'wrong-label','unavailable','restart-race')) {
        $script:scenario=$case
        $script:present=($case -ne 'already-absent')
        $script:recovered=$false
        $script:removed=$false
        $script:savedLog=$false
        $errorSeen=$null
        try { Repair-LocalWorkerLock '/fixture/source' 'fixture-image' 'fixture-volume' $testRoot }
        catch { $errorSeen=$_ }
        if ($case -in 'stopped','already-absent') {
            if ($errorSeen -or -not $script:recovered) { throw "Expected recovery for ${case}: $errorSeen" }
        } else {
            if (-not $errorSeen -or $script:recovered -or $script:removed) { throw "Unsafe recovery: $case" }
        }
        $passed++
    }
    foreach ($case in @('absent-owned','absent-released','ownership-unavailable')) {
        $script:scenario=$case
        $script:present=$false
        $mayClean = Complete-LocalWorker '/fixture/source' 'fixture-image' 'fixture-volume' $worker $testRoot
        if ($mayClean -ne ($case -eq 'absent-released')) { throw "Unsafe staged-source cleanup: $case" }
        $passed++
    }
    Write-Host "Local worker host tests: $passed passed"
} finally {
    $actual=(Resolve-Path -LiteralPath $testRoot).ProviderPath
    if ($actual -ne [IO.Path]::GetFullPath($testRoot)) { throw 'Unexpected test directory' }
    Remove-Item -LiteralPath $actual -Recurse -Force
}
