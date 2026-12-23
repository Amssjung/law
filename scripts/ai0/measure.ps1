param([Parameter(Mandatory)][ValidateSet('model','longrun','retrieval')][string]$Experiment)
$ErrorActionPreference = 'Stop'
$dir = Join-Path $PWD 'logs/ai/ai-0'
New-Item -ItemType Directory -Force $dir | Out-Null
$python = Join-Path $PWD '.venv/Scripts/python.exe'
$env:PYTHONUTF8 = '1'
$process = Start-Process -FilePath $python -WindowStyle Hidden -PassThru -ArgumentList @('-B','-m',"scripts.ai0.$Experiment") -RedirectStandardOutput "$dir/$Experiment.jsonl" -RedirectStandardError "$dir/$Experiment.err"
"time,gpu_used_mib,cpu_percent,available_mib" | Set-Content "$dir/$Experiment.csv"
while (-not $process.HasExited) {
    $gpu = nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits -i 0
    $cpu = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime
    $free = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory).AvailableMBytes
    "$(Get-Date -Format o),$gpu,$cpu,$free" | Add-Content "$dir/$Experiment.csv"
    Start-Sleep -Milliseconds 500
}
$process.WaitForExit()
Get-Content "$dir/$Experiment.jsonl" -Tail 1
if ($process.ExitCode) { Get-Content "$dir/$Experiment.err" -Tail 12; exit $process.ExitCode }
