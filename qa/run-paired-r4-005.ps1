[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PortableSource,
    [Parameter(Mandatory)][string]$OutputRoot,
    [ValidateRange(180,1800)][int]$TimeoutSeconds = 900,
    [ValidateSet('windows-ci','local-windows')][string]$HostScope = 'local-windows'
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Windows required; Linux/source runs are not EXE evidence.'
}
$baseline = '53ee62805e8380439241b1a5d31acd5ec929adc2'
$exeSHA = '6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423'
$expectedModules = @('numpy','pandas','curl_cffi','curl_cffi.requests','curl_cffi.curl',
    'yfinance','akshare','daxia.market_data','daxia.market_fetch','daxia.scanner',
    'daxia.alerts','daxia.observer','exchange_calendars','tzdata','py_mini_racer',
    'daxia.trading_calendar','runtime.tzdata','runtime.mini_racer','runtime.trading_calendar')
function NowUtc { [DateTimeOffset]::UtcNow.ToString('o') }
function HashFile([string]$p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function HashString([string]$s) {
    $a=[Security.Cryptography.SHA256]::Create()
    try { ([BitConverter]::ToString($a.ComputeHash([Text.Encoding]::UTF8.GetBytes($s)))).Replace('-','').ToLowerInvariant() }
    finally { $a.Dispose() }
}
function WriteJson($obj,[string]$p) {
    $obj | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $p -Encoding UTF8
}
function AddJsonLine($obj,[string]$p){
    $obj | ConvertTo-Json -Depth 8 -Compress | Add-Content -LiteralPath $p -Encoding UTF8
}
$source = (Resolve-Path -LiteralPath $PortableSource).Path
$inputExe=Join-Path $source 'DaxiaAI.exe'
$inputMarker=Join-Path $source 'BUILD_SHA'
foreach($n in @('DaxiaAI.exe','BUILD_SHA','config.json','VERSION')) {
    $p=Join-Path $source $n
    if (!(Test-Path -LiteralPath $p -PathType Leaf)) { throw "Missing source $n" }
    if ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw "Source file is reparse point: $n"}
}
if ((HashFile $inputExe) -ne $exeSHA) {throw 'Wrong EXE SHA256; stop before running.'}
if ((Get-Item -LiteralPath $inputExe).Length -ne 85292741) {throw 'Wrong EXE length.'}
if ((Get-Content -LiteralPath $inputMarker -Raw).Trim() -ne $baseline) {throw 'Wrong BUILD_SHA; stop before running.'}
$out = [IO.Path]::GetFullPath($OutputRoot)
if (Test-Path -LiteralPath $out) {throw 'OutputRoot already exists; use a new directory to guarantee fresh reports.'}
if ($out.StartsWith($source + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {throw 'OutputRoot may not be under source portable.'}
$parent = Split-Path -Parent $out
if (!(Test-Path -LiteralPath $parent -PathType Container)) {throw 'Parent directory must already exist.'}
if ((Get-Item -LiteralPath $parent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'Output parent is a reparse point.'}
New-Item -ItemType Directory -Path $out | Out-Null
$evidenceRoot=Join-Path $out 'evidence'
New-Item -ItemType Directory -Path $evidenceRoot | Out-Null
$normalPath = $env:Path
$restricted = "$($env:SystemRoot)\System32;$($env:SystemRoot)"
$cmdExe=Join-Path $env:SystemRoot 'System32\cmd.exe'
$taskKill=Join-Path $env:SystemRoot 'System32\taskkill.exe'
$sourceManifest= @()
foreach($n in @('DaxiaAI.exe','BUILD_SHA','config.json','VERSION')){
    $p=Join-Path $source $n
    $sourceManifest += [ordered]@{name=$n; bytes=(Get-Item -LiteralPath $p).Length; sha256=(HashFile $p)}
}
$hostEvidence=[ordered]@{issue='BUG-R4-005'; reviewed_commit=$baseline; scope=$HostScope;
    windows_version=[Environment]::OSVersion.VersionString; powershell=$PSVersionTable.PSVersion.ToString();
    user_interactive=[Environment]::UserInteractive; session_id=(Get-Process -Id $PID).SessionId;
    normal_path_sha256=(HashString $normalPath); normal_path_entry_count=@($normalPath.Split(';')).Count;
    restricted_path=$restricted; timeout_seconds_each=$TimeoutSeconds;
    python_installation_verified_absent=$false; source_manifest=$sourceManifest;
    limitation='This checks PATH isolation, not whether Python is physically installed. Exact EXE has no per-check streaming log; a missing report before exit is expected. All scopes need independent DA-003 review.'}
WriteJson $hostEvidence (Join-Path $evidenceRoot 'host.json')

# Process/GUI observation is scoped to descendants of the exact launched CMD.
# No command lines, full environment, unrelated process details or desktop screenshots are collected.
function ObserveTree([int]$rootPid,[string]$log,[double]$elapsed,[string]$mode) {
    try {
        $rows=@(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
        $ids = New-Object 'System.Collections.Generic.HashSet[int]'
        [void]$ids.Add($rootPid)
        do {
            $changed=$false
            foreach($r in $rows) {
                if ($ids.Contains([int]$r.ParentProcessId) -and $ids.Add([int]$r.ProcessId)) { $changed=$true }
            }
        } while($changed)
        $children=@()
        foreach($r in $rows) {
            if (!$ids.Contains([int]$r.ProcessId)) {continue}
            $pr=Get-Process -Id ([int]$r.ProcessId) -ErrorAction SilentlyContinue
            if ($null -eq $pr) {continue}
            try{
                $children += [ordered]@{
                    pid=[int]$r.ProcessId; parent_pid=[int]$r.ParentProcessId; image=$r.Name;
                    session_id=$pr.SessionId; start_utc=$pr.StartTime.ToUniversalTime().ToString('o');
                    cpu_seconds=$pr.CPU; working_set_bytes=$pr.WorkingSet64;
                    handle_count=$pr.HandleCount; window_handle=$pr.MainWindowHandle.ToInt64();
                    window_title=$pr.MainWindowTitle; responding=$pr.Responding
                }
            } catch { $children += [ordered]@{pid=[int]$r.ProcessId; parent_pid=[int]$r.ParentProcessId; image=$r.Name; detail_error=$_.Exception.Message} }
        }
        AddJsonLine ([ordered]@{utc=(NowUtc);mode=$mode;elapsed_seconds=$elapsed;processes=$children}) $log
    } catch {
        AddJsonLine ([ordered]@{utc=(NowUtc);mode=$mode;elapsed_seconds=$elapsed;observation_error=$_.Exception.Message}) $log
    }
}
function StartPairedRun([string]$mode,[string]$runPath) {
    $dir=Join-Path $out $mode
    $portable=Join-Path $dir 'portable'
    $ambient=Join-Path $dir 'ambient'
    $logDir=Join-Path $evidenceRoot $mode
    $tempDir=Join-Path $dir 'temp'
    New-Item -ItemType Directory -Path $dir,$portable,$ambient,$logDir,$tempDir | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $ambient 'DaxiaAI') | Out-Null
    foreach($n in @('DaxiaAI.exe','BUILD_SHA','config.json','VERSION')) {
        Copy-Item -LiteralPath (Join-Path $source $n) -Destination (Join-Path $portable $n)
    }
    foreach($item in $sourceManifest){
        if((HashFile (Join-Path $portable $item.name)) -ne $item.sha256){throw "Copied file mismatch: $($item.name)"}
    }
    $sentinel=Join-Path $ambient 'DaxiaAI\legacy-sentinel.txt'
    Set-Content -LiteralPath $sentinel -Value 'BUG-R4-005 fabricated QA sentinel only' -Encoding ASCII
    $sentinelHash=HashFile $sentinel
    # No historical databases or pre-existing self-test report are copied.
    $report=Join-Path $portable 'R4-Test-Data\DaxiaAI\self_test_report.json'
    $ambientReport=Join-Path $ambient 'DaxiaAI\self_test_report.json'
    if((Test-Path -LiteralPath $report) -or (Test-Path -LiteralPath $ambientReport)){throw 'Unexpected preexisting report.'}
    $launcher=Join-Path $portable 'qa-launch.cmd'
    $cmdLines=@('@echo off','setlocal DisableDelayedExpansion','echo CMD_START',
        'start "" /b /wait ".\DaxiaAI.exe" --self-test',
        'set "rc=%errorlevel%"','echo CMD_EXIT_CODE=%rc%','exit /b %rc%')
    Set-Content -LiteralPath $launcher -Value $cmdLines -Encoding ASCII
    $trace=Join-Path $logDir 'process-window-trace.jsonl'
    $stdout=Join-Path $logDir 'stdout.log'
    $stderr=Join-Path $logDir 'stderr.log'
    $launchEvidence=[ordered]@{mode=$mode; run_path_sha256=(HashString $runPath); run_path_entry_count=@($runPath.Split(';')).Count;
        expected_report_relpath='portable/R4-Test-Data/DaxiaAI/self_test_report.json'; ambient_relpath='ambient';
        actual_exe_sha256=(HashFile (Join-Path $portable 'DaxiaAI.exe')); build_sha=$baseline;
        timeout_seconds=$TimeoutSeconds; report_absent_before=$true;
        launched_by='absolute cmd.exe /d /c qa-launch.cmd using START /B /WAIT'; pythonhome_removed=$true; pythonpath_removed=$true;
        temporary_directory='fresh sibling per mode'; launch_utc=$null; exit_utc=$null; pid=$null;
        timed_out=$false; timed_out_cleanup_attempted=$false; exit_code=$null; run_status='not_started'}
    $old=[ordered]@{}
    foreach($key in @('PATH','LOCALAPPDATA','PYTHONHOME','PYTHONPATH','TEMP','TMP')){
        $old[$key]=[Environment]::GetEnvironmentVariable($key,'Process')
    }
    try{
        [Environment]::SetEnvironmentVariable('PATH',$runPath,'Process')
        [Environment]::SetEnvironmentVariable('LOCALAPPDATA',$ambient,'Process')
        [Environment]::SetEnvironmentVariable('PYTHONHOME',$null,'Process')
        [Environment]::SetEnvironmentVariable('PYTHONPATH',$null,'Process')
        [Environment]::SetEnvironmentVariable('TEMP',$tempDir,'Process')
        [Environment]::SetEnvironmentVariable('TMP',$tempDir,'Process')
        $launchEvidence.launch_utc=NowUtc
        $p=Start-Process -FilePath $cmdExe -ArgumentList @('/d','/c','qa-launch.cmd') -WorkingDirectory $portable -NoNewWindow -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
        $launchEvidence.pid=$p.Id
    } finally {
        foreach($key in $old.Keys){[Environment]::SetEnvironmentVariable($key,$old[$key],'Process')}
    }
    $initialStart=$null
    try { $initialStart=$p.StartTime.ToUniversalTime() } catch { $launchEvidence.process_start_identity_unavailable=$_.Exception.Message }
    $clock=[Diagnostics.Stopwatch]::StartNew()
    $launchEvidence.run_status='running'
    WriteJson $launchEvidence (Join-Path $logDir 'run.json')
    while (!$p.HasExited -and $clock.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        ObserveTree $p.Id $trace ([Math]::Round($clock.Elapsed.TotalSeconds,3)) $mode
        if ((Test-Path -LiteralPath $report) -and !$launchEvidence.Contains('first_report_observed_utc')){
            $launchEvidence.first_report_observed_utc=NowUtc
            WriteJson $launchEvidence (Join-Path $logDir 'run.json')
        }
        $ms=[Math]::Min(2000,[Math]::Max(0,[int](($TimeoutSeconds-$clock.Elapsed.TotalSeconds)*1000)))
        if($ms -gt 0){[void]$p.WaitForExit($ms)}
    }
    $launchEvidence.observation_elapsed_seconds=[Math]::Round($clock.Elapsed.TotalSeconds,3)
    if (!$p.HasExited) {
        $launchEvidence.timed_out=$true; $launchEvidence.run_status='timeout_no_completion'
        ObserveTree $p.Id $trace ([Math]::Round($clock.Elapsed.TotalSeconds,3)) $mode
        # Only after the fixed generous deadline; verify original process identity.
        $live=Get-Process -Id $p.Id -ErrorAction SilentlyContinue
        if ($null -ne $initialStart -and $null -ne $live -and !$live.HasExited -and $live.ProcessName -eq 'cmd' -and $live.StartTime.ToUniversalTime() -eq $initialStart){
            $launchEvidence.timed_out_cleanup_attempted=$true
            & $taskKill /PID $p.Id /T /F 2>&1 | Out-File -LiteralPath (Join-Path $logDir 'timeout-owned-process-tree-cleanup.log') -Encoding UTF8
            [void]$p.WaitForExit(10000)
        }
        if(!$p.HasExited){$launchEvidence.run_status='timeout_process_still_running'}
        else {$launchEvidence.cleanup_cmd_exit_code=$p.ExitCode}
    } else {
        $launchEvidence.exit_code=$p.ExitCode
        $launchEvidence.run_status='completed'
    }
    $launchEvidence.exit_utc=NowUtc
    if(!(Test-Path -LiteralPath $trace)){ObserveTree $p.Id $trace ([Math]::Round($clock.Elapsed.TotalSeconds,3)) $mode}
    $launchEvidence.report_exists_after=(Test-Path -LiteralPath $report -PathType Leaf)
    $launchEvidence.ambient_report_exists=(Test-Path -LiteralPath $ambientReport)
    $launchEvidence.ambient_sentinel_unchanged=((HashFile $sentinel) -eq $sentinelHash)
    $launchEvidence.executable_unchanged=((HashFile (Join-Path $portable 'DaxiaAI.exe')) -eq $exeSHA)
    $launchEvidence.report_valid_for_acceptance=$false
    $launchEvidence.report_check_total=$null; $launchEvidence.report_ok_count=$null
    $launchEvidence.report_false_count=$null; $launchEvidence.confirmed_failed_modules=@()
    if($launchEvidence.report_exists_after) {
        $evidenceReport=Join-Path $logDir 'new-self_test_report.json'
        Copy-Item -LiteralPath $report -Destination $evidenceReport
        $launchEvidence.report_sha256=HashFile $evidenceReport
        try{
            $rawJson=Get-Content -LiteralPath $evidenceReport -Raw
            if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) {
                $parsed=$rawJson | ConvertFrom-Json -DateKind String
            } else { $parsed=$rawJson | ConvertFrom-Json }
            $checks=@($parsed.checks)
            $names=@($checks | ForEach-Object { $_.module })
            $launchEvidence.report_check_total=$checks.Count
            $launchEvidence.report_ok_count=@($checks | Where-Object {$_.ok -eq $true}).Count
            $launchEvidence.report_false_count=@($checks | Where-Object {$_.ok -eq $false}).Count
            $launchEvidence.confirmed_failed_modules=@($checks | Where-Object {$_.ok -eq $false} | ForEach-Object {$_.module})
            $launchEvidence.report_created_utc=[string]$parsed.created_at
            $launchEvidence.report_frozen=($parsed.frozen -eq $true)
            $launchEvidence.report_executable_matches=([IO.Path]::GetFullPath([string]$parsed.executable) -eq [IO.Path]::GetFullPath((Join-Path $portable 'DaxiaAI.exe')))
            $created=if($parsed.created_at -is [DateTime]) { [DateTimeOffset]$parsed.created_at } elseif($parsed.created_at -is [DateTimeOffset]) { $parsed.created_at } else { [DateTimeOffset]::Parse([string]$parsed.created_at,[Globalization.CultureInfo]::InvariantCulture) }
            $fresh=($created -ge [DateTimeOffset]::Parse($launchEvidence.launch_utc) -and $created -le [DateTimeOffset]::Parse($launchEvidence.exit_utc))
            $launchEvidence.report_timestamp_in_run=$fresh
            $missing=@($expectedModules | Where-Object {$_ -notin $names})
            $launchEvidence.report_missing_expected_modules=$missing
            $unique=@($names | Sort-Object -Unique)
            $launchEvidence.report_valid_for_acceptance=(
                !$launchEvidence.timed_out -and $launchEvidence.exit_code -eq 0 -and
                $launchEvidence.report_frozen -and $parsed.ok -eq $true -and $fresh -and
                $launchEvidence.report_executable_matches -and $checks.Count -eq 19 -and
                $unique.Count -eq 19 -and $missing.Count -eq 0 -and $launchEvidence.report_ok_count -eq 19 -and
                $launchEvidence.ambient_sentinel_unchanged -and !$launchEvidence.ambient_report_exists -and $launchEvidence.executable_unchanged)
        }catch{$launchEvidence.report_parse_error=$_.Exception.Message}
    }
    $launchEvidence.stdout_bytes=if(Test-Path -LiteralPath $stdout){(Get-Item -LiteralPath $stdout).Length}else{$null}
    $launchEvidence.stderr_bytes=if(Test-Path -LiteralPath $stderr){(Get-Item -LiteralPath $stderr).Length}else{$null}
    $launchEvidence.per_check_streaming_available=$false
    $launchEvidence.per_check_limitation='Exact GUI EXE buffers checks in memory; report only at end; do not infer last module from absent logs.'
    WriteJson $launchEvidence (Join-Path $logDir 'run.json')
    return $launchEvidence
}

$results=@()
$hadException=$false
foreach($m in @('normal','restricted')){
    $pathForMode=if($m -eq 'normal'){$normalPath}else{$restricted}
    try{
        $rr=StartPairedRun $m $pathForMode
        $results += $rr
        if($rr.run_status -eq 'timeout_process_still_running'){throw 'Own timed-out process stayed alive; do not start another run on this host.'}
    } catch {
        $hadException=$true
        WriteJson ([ordered]@{mode=$m;utc=(NowUtc);error=$_.Exception.Message}) (Join-Path $evidenceRoot ("harness-error-" + $m + ".json"))
        break
    }
}
$bothPassed=($results.Count -eq 2 -and !$hadException -and @($results | Where-Object {$_.report_valid_for_acceptance}).Count -eq 2)
$summary=[ordered]@{issue='BUG-R4-005';commit=$baseline;exe_sha256=$exeSHA;host_scope=$HostScope;timeout_seconds_each=$TimeoutSeconds;
    runs_attempted=$results.Count;harness_exception=$hadException;both_completed_and_valid=$bothPassed; results=$results;
    production_authorized=$false;bug_closed=$false;clean_machine_without_python_verified=$false;
    next='DA-003 independent reproduction and physical clean-machine GUI/ledger acceptance; GPT closure only.'}
WriteJson $summary (Join-Path $evidenceRoot 'paired-summary.json')
$manifest=@(Get-ChildItem -LiteralPath $evidenceRoot -File -Recurse | ForEach-Object {
    $rel=$_.FullName.Substring($evidenceRoot.Length+1).Replace('\','/')
    "$(HashFile $_.FullName)  $rel"
})
$manifest | Set-Content -LiteralPath (Join-Path $evidenceRoot 'SHA256SUMS.txt') -Encoding UTF8
$summary | ConvertTo-Json -Depth 12
if($bothPassed){exit 0}else{exit 1}

