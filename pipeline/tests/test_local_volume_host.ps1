# Exercise the actual runner's early routing with a fake Docker command only.
$ErrorActionPreference='Stop'
$runner=Join-Path (Split-Path -Parent $PSScriptRoot) 'run-docker.ps1'
$fixture=@{expectedVolume='reviewed-local-state'; calls=0; missing=$false}
Set-Item function:docker -Value ({
    $fixture.calls++
    $arguments=@($args)
    if($arguments -contains 'version'){return 'linux'}
    if($arguments -contains 'inspect'){
        $position=[array]::IndexOf($arguments,'inspect')
        if($arguments[$position+1] -ne $fixture.expectedVolume){
            throw "Runner selected '$($arguments[$position+1])'; expected '$($fixture.expectedVolume)'"
        }
        if($fixture.missing){throw 'Selected volume does not exist'}
        return $fixture.expectedVolume
    }
    if($arguments -contains 'run'){
        $expected="type=volume,source=$($fixture.expectedVolume),target=/state,readonly"
        if($arguments -notcontains $expected){throw 'Report did not mount the exact volume read-only'}
        return 'Fixture policy report'
    }
    throw 'Unexpected Docker operation; no real Docker command is permitted in this test'
}.GetNewClosure())
$global:LASTEXITCODE=0
& $runner -Mode report -Volume $fixture.expectedVolume | Out-Null
if($fixture.calls -ne 3){throw 'Explicit volume routing failed'}
$fixture.expectedVolume='badger-politics-nightly'
& $runner -Mode report | Out-Null
if($fixture.calls -ne 6){throw 'Default volume routing changed'}
foreach($invalid in @('bad/name','bad,name','--bad')){
    $before=$fixture.calls
    $rejected=$false
    try { & $runner -Mode report -Volume $invalid | Out-Null } catch { $rejected=$true }
    if(!$rejected -or $fixture.calls -ne $before){throw 'Invalid volume reached Docker'}
}
$before=$fixture.calls
$rejected=$false
try { & $runner -Mode ci -Volume 'reviewed-local-state' | Out-Null } catch { $rejected=$true }
if(!$rejected -or $fixture.calls -ne $before){throw 'CI accepted a state volume'}
$fixture.expectedVolume='missing-reviewed-state'
$fixture.missing=$true
$before=$fixture.calls
$rejected=$false
try { & $runner -Mode run -Volume $fixture.expectedVolume | Out-Null } catch { $rejected=$true }
if(!$rejected -or $fixture.calls -ne $before+2){throw 'Missing explicit volume was not rejected before build or creation'}
Write-Output 'Local volume host tests: 7 passed'
