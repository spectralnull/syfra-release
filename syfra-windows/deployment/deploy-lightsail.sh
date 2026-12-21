#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
profile=$(python3 -I -B deployment/target.py) || exit 2
mapfile -t fields <<< "$profile"
[[ ${#fields[@]} == 6 && $# -le 1 ]] || exit 2
target=${fields[0]}
host=${fields[1]}
user=${fields[2]}
key=${fields[3]}
mode=-Standalone
if [[ ${fields[4]} == shared ]]; then mode="-RequiredPools '${fields[5]}'"; fi
remote="$user@$host"
options=(-o StrictHostKeyChecking=yes -o ForwardAgent=no -o ClearAllForwardings=yes -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=15 -o ServerAliveInterval=20 -i "$key")
run_ps() {
    local encoded
    encoded=$(printf '%s' "\$ProgressPreference='SilentlyContinue'; $1" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
    ssh "${options[@]}" "$remote" powershell.exe -NoProfile -NonInteractive -EncodedCommand "$encoded"
}
preflight() {
    run_ps "& { $(cat deployment/windows/preflight.ps1)
} $mode"
}
action=${1:---full}
echo "Syfra Windows $action -> $target ($remote)" >&2
case "$action" in
    --preflight) preflight; exit ;;
    --status|--smoke) run_ps "$(cat deployment/windows/"${action#--}".ps1)"; exit ;;
    --full|--frontend|--bingx|--stage-bingx)
        candidate=$(python3 -B deployment/release.py verify)
        mapfile -t release <<<"$candidate"
        [[ ${#release[@]} == 4 ]]
        file=${release[0]}
        id=${release[1]}
        sum=${release[2]}
        scriptHash=${release[3]}
        [[ "$id" =~ ^[0-9]{14}-[a-f0-9]{12}$ && "$sum" =~ ^[a-f0-9]{64}$ ]]
        arguments="-ReleaseId $id -Hash $sum"
        if [[ "$action" == --bingx ]]; then action=--full; arguments+=" -EnableBingX"; fi
        ;;
    --rollback) arguments=''; scriptHash=$(sha256sum deployment/windows/deploy.ps1 | cut -d' ' -f1) ;;
    *) echo 'Use --preflight | --status | --smoke | --frontend | --stage-bingx | --bingx | --full | --rollback' >&2; exit 2 ;;
esac
if [[ "$action" == --stage-bingx ]]; then
    [[ ${fields[4]} == standalone ]] || { echo 'RDP installation requires the dedicated host' >&2; exit 2; }
    # Only an archive in the unprivileged user's home. No elevated commands, deployment or app changes.
    run_ps "\$ErrorActionPreference='Stop'; if(\$env:USERNAME -ne '$user' -or (Get-Location).Path -ne \$env:USERPROFILE){throw 'Unexpected SSH home'}; if([IO.DriveInfo]::new('C').AvailableFreeSpace -lt 12GB){throw 'Insufficient space'}; Write-Output \$env:USERPROFILE"
    scp "${options[@]}" "$file" "$remote:Syfra-$id.zip"
    [[ "$(python3 -B deployment/release.py verify)" == "$candidate" ]]
    run_ps "\$ErrorActionPreference='Stop'; if((Get-FileHash -LiteralPath \"\$env:USERPROFILE\\Syfra-$id.zip\").Hash -ne '$sum'){throw 'Transfer SHA-256 mismatch'}"
    printf 'Staged only. Release %s, SHA-256 %s. Use the elevated RDP procedure in deployment/README.md.\n' "$id" "$sum"
    exit 0
fi
preflight
dir="C:/Deploy/incoming/SyfraWindows/$(cat /proc/sys/kernel/random/uuid)"
run_ps "\$ErrorActionPreference='Stop'; New-Item -Type Directory -Path '$dir' -Force | Out-Null; icacls.exe '$dir' /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null; exit \$LASTEXITCODE"
if [[ "$action" != --rollback ]]; then
    scp "${options[@]}" "$file" "$remote:$dir/$id.zip"
    [[ "$(python3 -B deployment/release.py verify)" == "$candidate" ]]
fi
scp "${options[@]}" deployment/windows/deploy.ps1 "$remote:$dir/deploy.ps1"
run_ps "\$ErrorActionPreference='Stop'; if ((Get-FileHash '$dir/deploy.ps1').Hash -ne '$scriptHash') {throw 'Script SHA-256 mismatch'}; & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$dir/deploy.ps1' -Action ${action#--} $arguments $mode; exit \$LASTEXITCODE"
run_ps "$(cat deployment/windows/status.ps1)"
