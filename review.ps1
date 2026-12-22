param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')]
    [string]$SshHost,
    [Parameter(Position = 1)]
    [ValidatePattern('^[a-f0-9]{16}$')]
    [string]$Id
)
$command = 'sudo -u vision-media /opt/bilibili2LLM/.venv/bin/python -B /opt/bilibili2LLM/interactions.py'
if ($Id) { $command += " $Id" }
ssh -t -o StrictHostKeyChecking=yes $SshHost $command
exit $LASTEXITCODE
