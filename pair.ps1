param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')]
    [string]$SshHost
)
$ErrorActionPreference = 'Stop'
# Keep the one-time code in this terminal. SSH and sudo handle their own prompts.
ssh -t -o StrictHostKeyChecking=yes $SshHost "sudo -u vision-api env STATE_DIRECTORY=/var/lib/vision-api /opt/bilibili2LLM/.venv/bin/python -B /opt/bilibili2LLM/watch.py"
if ($LASTEXITCODE -ne 0) { throw 'Pairing failed' }
