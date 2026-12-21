#!/usr/bin/env bash
# First connection by the operator. SSH alone prompts on the controlling terminal.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $# == 0 ]] || { echo 'Execute sem argumentos. Nunca passe uma senha ao script.' >&2; exit 2; }
profile=$(python3 -I -B deployment/target.py --initial) || exit 2
mapfile -t fields <<< "$profile"
[[ ${#fields[@]} == 8 ]] || exit 2
target=${fields[0]}
host=${fields[1]}
user=${fields[2]}
key=${fields[3]}
fingerprint=${fields[6]}
server=${fields[7]}
[[ -f "$key" && -f "$key.pub" ]] || { echo 'Identidade de envio ausente.' >&2; exit 1; }
read -r algorithm blob _ <"$key.pub"
[[ "$algorithm" == ssh-ed25519 && "$blob" =~ ^[a-zA-Z0-9+/]{68}$ ]] &&
    [[ "$(printf '%s %s\n' "$algorithm" "$blob" | ssh-keygen -lf - | awk '{print $2}')" == "$fingerprint" ]] ||
    { echo 'Chave pública de envio divergente.' >&2; exit 1; }
# Enforce the ED25519 host identity independently confirmed over RDP.
known=$(ssh-keygen -F "$host" -f "$HOME/.ssh/known_hosts" | awk '$2=="ssh-ed25519"{print $0}') || true
if [[ -z "$known" || "$(printf '%s\n' "$known" | ssh-keygen -lf - | awk '{print $2}' | sort -u)" != "$server" ]]; then
    echo 'Identidade do servidor ausente ou divergente. Confira pelo RDP.' >&2
    exit 1
fi
python3 -B deployment/release.py verify >/dev/null
options=(-o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519
    -o IdentitiesOnly=yes -o ConnectTimeout=15 -o ForwardAgent=no -o ClearAllForwardings=yes
    -o ControlPath=none -i "$key")
printf 'Destino • %s@%s\nChave pública de envio • %s\n' "$user" "$host" "$fingerprint"
echo 'Se o OpenSSH pedir a senha, digite a da conta de envio neste terminal e pressione Enter. A digitação é invisível.'
# No private key, password or operator-controlled comment is sent in the script.
setup=$(cat <<'PS'
$ErrorActionPreference = 'Stop'
try {
    if ($env:USERNAME -ne 'EXPECTED_USER') { throw 'Conta inesperada' }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Requer conta comum' }
    $directory = Join-Path $env:USERPROFILE '.ssh'
    $file = Join-Path $directory 'authorized_keys'
    $blob = 'PUBLIC_BLOB'
    foreach ($path in $directory,$file) {
        if ((Test-Path -LiteralPath $path) -and ((Get-Item -Force -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Caminho redirecionado'
        }
    }
    if (!(Test-Path -LiteralPath $directory)) { [void][IO.Directory]::CreateDirectory($directory) }
    $existing = ''
    if (Test-Path -LiteralPath $file) {
        if ((Get-Item -Force -LiteralPath $file).LinkType -eq 'HardLink') { throw 'Arquivo com outro vinculo' }
        $existing = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($file))
        if ($existing.Contains([char]0)) { throw 'Confira a codificacao do arquivo authorized_keys' }
    }
    if (!$existing.Contains($blob)) {
        $eol = [Environment]::NewLine
        [IO.File]::AppendAllText($file,$eol+'ssh-ed25519 '+$blob+' syfra-deploy'+$eol,[Text.Encoding]::ASCII)
    }
    $prints = & "$env:windir\System32\OpenSSH\ssh-keygen.exe" -lf $file
    if ($LASTEXITCODE -or !(($prints -join ' ').Contains('PUBLIC_FINGERPRINT'))) { throw 'Chave nao confirmada' }
    Write-Output 'Chave conferida no perfil de EXPECTED_USER.'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
PS
)
setup=${setup//EXPECTED_USER/$user}
setup=${setup/PUBLIC_BLOB/$blob}
setup=${setup/PUBLIC_FINGERPRINT/$fingerprint}
encoded=$(printf '%s' "$setup" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
if ! ssh "${options[@]}" -o BatchMode=no -o NumberOfPasswordPrompts=1 \
    -o PreferredAuthentications=publickey,password -o PasswordAuthentication=yes \
    "$user@$host" powershell.exe -NoProfile -NonInteractive -EncodedCommand "$encoded"; then
    echo 'Acesso inicial ou cadastro de chave recusado. Nenhum ZIP enviado. Consulte deployment/README.md.' >&2
    exit 1
fi
echo 'Verificando a entrada por chave e transferindo somente o ZIP.'
export SYFRA_WINDOWS_TARGET="$target" SYFRA_SSH_USER="$user" SYFRA_SSH_KEY="$key"
exec ./deployment/deploy-lightsail.sh --stage-bingx
